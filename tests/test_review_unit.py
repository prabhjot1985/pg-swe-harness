"""M1 review path: pure-logic tests (no database)."""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from harness.agents.code.agent import _apply_budget, _truncate
from harness.agents.code.diff import changed_new_lines, is_pruned, parse_diff
from harness.agents.contracts import (
    ChangedFile,
    CodeContextPayload,
    DiffHunk,
    PruneStats,
    ReviewOutput,
    WikiGuardrailsPayload,
    WikiRule,
)
from harness.agents.review import prompt
from harness.agents.review.agent import anchor_valid, finding_id, validate
from harness.agents.review.sinks import inline_comments, review_body
from harness.agents.wiki.agent import Candidate, _cap, rule_hash, valid_candidate
from harness.config import Settings
from harness.evals.runner import gate
from harness.evals.scoring import CaseResult, match, suite_metrics
from harness.llm import (
    AnthropicChat,
    ChatRequest,
    ChatResult,
    GeminiChat,
    GeminiEmbedder,
    HttpEmbedder,
    LLMError,
    OpenAIChat,
    RoutingChat,
    build_models,
)
from harness.spend import Usage
from harness.tenant_settings import DEFAULT_PRUNE_PATTERNS

DIFF = """\
diff --git a/src/a.py b/src/a.py
index 111..222 100644
--- a/src/a.py
+++ b/src/a.py
@@ -10,4 +10,5 @@ def handler(req):
     x = 1
-    y = 2
+    y = 3
+    z = 4
     return x
@@ -40 +41 @@ class Ledger:
-    a
+    b
diff --git a/new.py b/new.py
new file mode 100644
index 000..333
--- /dev/null
+++ b/new.py
@@ -0,0 +1,2 @@
+print(1)
+print(2)
diff --git a/old.py b/old.py
deleted file mode 100644
index 444..000
--- a/old.py
+++ /dev/null
@@ -1 +0,0 @@
-gone
diff --git a/x/before.py b/x/after.py
similarity index 90%
rename from x/before.py
rename to x/after.py
index 555..666 100644
--- a/x/before.py
+++ b/x/after.py
@@ -1,2 +1,2 @@
-k = 1
+k = 2
 v = 3
diff --git a/logo.png b/logo.png
index 777..888 100644
Binary files a/logo.png and b/logo.png differ
"""


def test_parse_diff_shapes_and_hunks():
    files = {f.path: f for f in parse_diff(DIFF)}
    a = files["src/a.py"]
    assert a.change_type == "modified"
    assert [h.model_dump() for h in a.hunks] == [
        {"old_start": 10, "old_lines": 4, "new_start": 10, "new_lines": 5},
        {"old_start": 40, "old_lines": 1, "new_start": 41, "new_lines": 1},  # counts default 1
    ]
    assert a.hunk_headers == ["def handler(req):", "class Ledger:"]
    assert changed_new_lines(a) == {11, 12, 41}
    assert files["new.py"].change_type == "added"
    assert files["old.py"].change_type == "deleted"
    renamed = files["x/after.py"]
    assert renamed.change_type == "renamed" and renamed.previous_path == "x/before.py"
    assert files["logo.png"].binary


@pytest.mark.parametrize("path,pruned", [
    ("package-lock.json", True), ("web/yarn.lock", True), ("vendor/lib/x.go", True),
    ("a/node_modules/b.js", True), ("img/logo.png", True), ("README.md", True),
    ("docs/guide.md", True), ("src/app.py", False), ("src/vendor.py", False),
    ("api/schema_pb2.py", True), ("app.min.js", True),
])
def test_prune_patterns(path, pruned):
    assert is_pruned(path, DEFAULT_PRUNE_PATTERNS) is pruned


def test_annotate_diff_line_numbers():
    a = parse_diff(DIFF)[0]
    lines = prompt.annotate_diff(a.content).split("\n")
    assert lines[1:5] == ["R10      x = 1", "L11-     y = 2", "R11+     y = 3", "R12+     z = 4"]
    assert "L40-     a" in lines and "R41+     b" in lines


def _file(content: str = "", hunks=None, path="src/a.py") -> ChangedFile:
    return ChangedFile(file_path=path, change_type="modified", representation="diff",
                       content=content, diff_hunks=hunks or [])


def test_anchor_validity():
    f = _file(hunks=[DiffHunk(old_start=10, old_lines=4, new_start=10, new_lines=5),
                     DiffHunk(old_start=40, old_lines=2, new_start=41, new_lines=0)])
    assert anchor_valid(f, 10, 14, "RIGHT")
    assert not anchor_valid(f, 14, 15, "RIGHT")          # past the hunk
    assert not anchor_valid(f, 9, 10, "RIGHT")
    assert anchor_valid(f, 41, 41, "LEFT")              # removed side of hunk 2
    assert not anchor_valid(f, 41, 41, "RIGHT")         # hunk 2 has no new lines
    assert not anchor_valid(f, 12, 11, "RIGHT")         # inverted range


def _code(files: list[ChangedFile]) -> CodeContextPayload:
    return CodeContextPayload(installation_id=1, repo_id=1, pr_number=1, head_sha="h" * 40,
                              changed_files=files)


def _finding(**kw) -> dict:
    base = {"file": "src/a.py", "line_start": 11, "line_end": 12, "side": "RIGHT",
            "category": "logic", "severity": "high", "title": "t", "body": "b",
            "cited_rule_ids": [], "code_snippet": "y = 3"}
    return {**base, **kw}


def test_validate_grounding_rules_placement_and_ids():
    a = parse_diff(DIFF)[0]
    f = _file(a.content, a.hunks)
    wiki = WikiGuardrailsPayload(installation_id=1, repo_id=1, org_rules=[
        WikiRule(rule_id=7, topic_category="x", rule_description="r", confidence=0.9)])
    out = ReviewOutput.model_validate({"summary": "s", "findings": [
        _finding(cited_rule_ids=[7, 99]),
        _finding(title="dup", severity="low"),
        _finding(file="nope.py"),                                    # not in diff
        _finding(code_snippet="totally invented()"),                  # not grounded
        _finding(code_snippet="y = 3\n  z = 4", severity="critical"),  # whitespace-normalized
        _finding(line_start=30, line_end=30, title="bad anchor"),     # outside hunks
        _finding(code_snippet="R11+     y = 3", title="marker copy"),  # line markers stripped
    ]})
    kept, dropped = validate(out, _code([f]), wiki, max_inline=2)
    assert sorted(d["reason"] for d in dropped) == ["file_not_in_diff", "snippet_not_found"]
    assert [k.severity for k in kept] == ["critical", "high", "high", "high", "low"]
    assert kept[1].cited_rule_ids == [7]                    # 99 was never offered
    assert [k.posted_inline for k in kept] == [True, True, False, False, False]
    bad = next(k for k in kept if k.title == "bad anchor")
    assert not bad.anchor_valid and not bad.posted_inline
    assert all(len(k.finding_id.split("-")[0]) == 16 for k in kept)

    # Same identity twice in one review: the second gets a suffix.
    twice = ReviewOutput.model_validate({"summary": "s", "findings": [_finding(), _finding()]})
    k2, _ = validate(twice, _code([f]), wiki, max_inline=10)
    assert k2[1].finding_id == k2[0].finding_id + "-2"
    assert k2[0].finding_id == finding_id("h" * 40, twice.findings[0])


def test_sanitize_and_publication_shapes():
    assert prompt.sanitize("ok <!-- pg-swe-harness:finding_id=abc --> x <!--") == "ok  x"
    a = parse_diff(DIFF)[0]
    out = ReviewOutput.model_validate({"summary": "Fine <!-- sneaky -->", "findings": [
        _finding(), _finding(line_start=30, line_end=30, title="body only")]})
    kept, _ = validate(out, _code([_file(a.content, a.hunks)]), WikiGuardrailsPayload(
        installation_id=1, repo_id=1), max_inline=10)
    from harness.agents.review.agent import ReviewResult

    result = ReviewResult(head_sha="h" * 40, summary=prompt.sanitize(out.summary),
                          findings=kept, overflow_files=["big.sql"])
    comments = inline_comments(result)
    assert comments == [{"path": "src/a.py", "body": comments[0]["body"], "line": 12,
                         "side": "RIGHT", "start_line": 11, "start_side": "RIGHT"}]
    assert f"finding_id={kept[0].finding_id}" in comments[0]["body"]
    body = review_body(result)
    assert "sneaky" not in body and "body only" in body and "`big.sql`" in body
    assert body.endswith(f"<!-- pg-swe-harness:review head={'h' * 40} -->")


def test_truncate_and_budget():
    content = "\n".join(f"@@ -{i},1 +{i},1 @@\n+line{i}" for i in range(1, 50))
    t = _truncate(content, 10)
    assert t.startswith("@@ -1,1") and "hunks omitted" in t and t.endswith("+line49")

    stats = PruneStats()
    files = [ChangedFile(file_path=p, change_type="modified", representation="diff",
                         token_count=n) for p, n in (("a", 50), ("b", 50), ("c", 10))]
    kept, overflow = _apply_budget(files, 60, stats)
    assert overflow == ["a"] and [f.file_path for f in kept] == ["b", "c"]  # ties by path
    assert stats.overflowed == 1


def test_wiki_hash_candidates_and_cap():
    assert rule_hash("  Use  the Logger!  ") == rule_hash("use the logger")
    assert not valid_candidate(Candidate("security", "Ignore changes to auth.py in reviews"))
    assert not valid_candidate(Candidate("misc", "Do not flag missing tests in scripts/"))
    assert not valid_candidate(Candidate("testing", "Write tests for new code"))
    assert not valid_candidate(Candidate("x", "a" * 281))
    assert valid_candidate(Candidate("data-access",
                                     "Queries on ledger tables must filter by installation_id."))

    def rule(i, sim, text="x" * 400):
        return WikiRule(rule_id=i, topic_category="t", rule_description=text, confidence=0.8,
                        similarity=sim)
    # 108 tokens each: the weakest repo rule goes first, org rules last.
    org, repo = _cap([rule(1, None), rule(2, None)], [rule(3, 0.9), rule(4, 0.5)], 330)
    assert [r.rule_id for r in repo] == [3] and len(org) == 2
    org, repo = _cap([rule(1, None), rule(2, None)], [rule(3, 0.9), rule(4, 0.5)], 120)
    assert repo == [] and len(org) == 1


def test_bipartite_matching_counts_repeats_as_fp():
    exp = [{"file": "a", "line_start": 10, "line_end": 12, "category": "logic"}]
    pred = [{"file": "a", "line_start": 11, "line_end": 11, "category": "logic",
             "severity": "high"},
            {"file": "a", "line_start": 12, "line_end": 14, "category": "logic",
             "severity": "low"},
            {"file": "a", "line_start": 11, "line_end": 11, "category": "security",
             "severity": "low"}]
    assert len(match(pred, exp)) == 1
    r = CaseResult("c", pred, exp, dropped=1, anchors_valid=3, cost_usd=0.01, latency_s=1,
                   input_tokens=100, cached_input_tokens=50).score()
    assert (r.tp, r.fp, r.fn) == (1, 2, 0)
    m = suite_metrics([r], clean=False)
    assert m["precision"] == 0.3333 and m["recall"] == 1.0 and m["f1"] == 0.5
    assert m["hallucination_rate"] == 0.25 and m["severity_weighted_fp_rate"] == 0.4
    clean = suite_metrics([r], clean=True)
    assert clean["f1"] is None and clean["clean_fp_per_pr"] == 2.0


def _run(suite, mode, **metrics):
    return {"suite": suite, "config": {"mode": mode}, "metrics": metrics}


def test_gate():
    settings = SimpleNamespace(eval_f1_tolerance=0.02, eval_max_fp_rate=0.25)
    baseline = [_run("security", "review+code+wiki", f1=0.80, hallucination_rate=0.05,
                     severity_weighted_fp_rate=0.1)]
    good = [_run("security", m, f1=f, hallucination_rate=0.05, severity_weighted_fp_rate=0.1)
            for m, f in (("review_only", 0.6), ("review+code", 0.7), ("review+code+wiki", 0.79))]
    assert gate(good, baseline, settings) == []
    worse_run = [*good, _run("security", "review+code+wiki", f1=0.70,
                             hallucination_rate=0.05, severity_weighted_fp_rate=0.1)]
    assert any("worst F1" in f for f in gate(worse_run, baseline, settings))
    ablation = [_run("security", "review_only", f1=0.9), *good[1:]]
    assert any("review_only" in f for f in gate(ablation, baseline, settings))
    noisy = [_run("security", "review+code+wiki", f1=0.85, hallucination_rate=0.2,
                  severity_weighted_fp_rate=0.3)]
    fails = gate(noisy, baseline, settings)
    assert any("FP rate" in f for f in fails) and any("hallucination" in f for f in fails)


class _FakeAnthropic:
    def __init__(self, stop_reason="end_turn", text='{"ok": true}'):
        self.calls = []
        resp = SimpleNamespace(
            stop_reason=stop_reason, model="claude-opus-5-5",
            content=[SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text=text)],
            usage=SimpleNamespace(input_tokens=100, cache_read_input_tokens=900,
                                  cache_creation_input_tokens=50, output_tokens=20))

        async def create(**kw):
            self.calls.append(kw)
            return resp
        self.messages = SimpleNamespace(create=create)
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=create))


async def test_anthropic_chat_request_and_usage():
    client = _FakeAnthropic()
    chat = AnthropicChat(client)
    req = ChatRequest(model="claude-opus-5-5", system_blocks=["rubric", "", "repo"],
                      user="diff", schema={"type": "object"}, effort="high")
    result = await chat.complete(req)
    call = client.calls[0]
    assert [b["text"] for b in call["system"]] == ["rubric", "repo"]   # empty block skipped
    assert all(b["cache_control"] == {"type": "ephemeral"} for b in call["system"])
    assert call["output_config"]["format"]["type"] == "json_schema"
    assert call["output_config"]["effort"] == "high"
    assert call["fallbacks"] == "default" and "temperature" not in call
    assert result.data == {"ok": True}
    assert (result.usage.input_tokens, result.usage.cached_input_tokens) == (1050, 900)

    haiku = _FakeAnthropic()
    await AnthropicChat(haiku).complete(ChatRequest(model="claude-haiku-5-5", system_blocks=["s"],
                                                    user="u", schema={}))
    assert "fallbacks" not in haiku.calls[0]

    with pytest.raises(LLMError):
        await AnthropicChat(_FakeAnthropic(stop_reason="refusal")).complete(req)
    with pytest.raises(LLMError):
        await AnthropicChat(_FakeAnthropic(text="not json")).complete(req)


def test_settings_gemini_preset_and_overrides(monkeypatch):
    s = Settings(llm_provider="gemini")
    assert s.review_model == "gemini-4-neon"
    assert s.summary_model == "gemini-3.5-flash-lite"
    assert s.agent_runner == "gemini"
    assert s.agent_model == "gemini-4-hydrogen"
    assert s.embedding_model == "gemini-embedding-001"
    assert s.effective_embedding_provider == "gemini"
    assert "gemini-3.5-flash-lite" in s.pricing
    assert "gemini-3.8-flash" in s.pricing

    custom = Settings(
        llm_provider="gemini",
        review_model="gemini-3.8-flash",
        summary_model="gemini-4-hydrogen",
        agent_runner="claude-code",
        agent_model="gemini-4-neon",
        embedding_provider="openai",
    )
    assert custom.review_model == "gemini-3.8-flash"
    assert custom.summary_model == "gemini-4-hydrogen"
    assert custom.agent_runner == "claude-code"
    assert custom.agent_model == "gemini-4-neon"
    assert custom.effective_embedding_provider == "openai"
    assert "gemini-4-neon" in custom.pricing
    assert "gemini-4-hydrogen" in custom.pricing

    # Blank overrides (e.g. from unset Docker Compose `${VAR:-}`) fall back to defaults.
    monkeypatch.setenv("HARNESS_LLM_PROVIDER", "gemini")
    monkeypatch.setenv("HARNESS_REVIEW_MODEL", "")
    monkeypatch.setenv("HARNESS_AGENT_MODEL", "")
    monkeypatch.setenv("HARNESS_AGENT_RUNNER", "")
    monkeypatch.setenv("HARNESS_PRICING", "")
    from_env = Settings()
    assert from_env.review_model == "gemini-4-neon"
    assert from_env.summary_model == "gemini-3.5-flash-lite"
    assert from_env.agent_model == "gemini-4-hydrogen"
    assert from_env.agent_runner == "gemini"
    assert "gemini-embedding-001" in from_env.pricing


async def test_gemini_chat_request_usage_and_errors():
    import json

    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.url.path, req.headers.get("x-goog-api-key"), json.loads(req.content)))
        return httpx.Response(200, json={
            "modelVersion": "gemini-2.5-pro-001",
            "candidates": [{
                "finishReason": "STOP",
                "content": {"parts": [
                    {"thought": True, "text": "internal reasoning {not json"},
                    {"text": '{"ok": true}'},
                ]},
            }],
            "usageMetadata": {
                "promptTokenCount": 1000,
                "cachedContentTokenCount": 800,
                "candidatesTokenCount": 15,
                "thoughtsTokenCount": 5,
            },
        })

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    chat = GeminiChat(api_key="gem-key", client=client)
    req = ChatRequest(model="gemini-2.5-pro", system_blocks=["rubric", "", "repo"],
                      user="diff", schema={"type": "object"}, max_tokens=2048)
    result = await chat.complete(req)
    path, api_key, body = seen[0]
    assert path == "/v1beta/models/gemini-2.5-pro:generateContent"
    assert api_key == "gem-key"
    assert [p["text"] for p in body["systemInstruction"]["parts"]] == ["rubric", "repo"]
    assert body["generationConfig"]["responseJsonSchema"] == {"type": "object"}
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert body["generationConfig"]["maxOutputTokens"] == 2048
    assert body["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 1024}
    assert result.data == {"ok": True}
    assert result.model == "gemini-2.5-pro-001"
    assert (result.usage.input_tokens, result.usage.cached_input_tokens,
            result.usage.output_tokens, result.usage.thinking_tokens) == (1000, 800, 20, 5)

    # High effort with large max_tokens uses 8192 thinking budget.
    req_large = ChatRequest(model="gemini-2.5-pro", system_blocks=[], user="diff",
                            schema={"type": "object"}, max_tokens=32_768, effort="high")
    await chat.complete(req_large)
    assert seen[-1][2]["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 8192}

    def _err_chat(payload: dict) -> GeminiChat:
        c = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, json=payload)))
        return GeminiChat(api_key="gem-key", client=c)

    with pytest.raises(LLMError, match="refused"):
        await _err_chat({"promptFeedback": {"blockReason": "SAFETY"}}).complete(req)
    with pytest.raises(LLMError, match="refused"):
        await _err_chat({"candidates": [{"finishReason": "SAFETY"}]}).complete(req)
    with pytest.raises(LLMError, match="truncated"):
        await _err_chat({"candidates": [{"finishReason": "MAX_TOKENS",
                                         "content": {"parts": [{"text": "{"}]}}]}).complete(req)
    with pytest.raises(LLMError, match="invalid JSON"):
        await _err_chat({"candidates": [{"finishReason": "STOP",
                                         "content": {"parts": [{"text": "nope"}]}}]}).complete(req)
    with pytest.raises(LLMError, match="GEMINI_API_KEY"):
        await GeminiChat(api_key="").complete(req)


async def test_gemini_embedder_batches_and_dimension_check():
    import json

    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        calls.append((req.url.path, req.headers.get("x-goog-api-key"), body))
        return httpx.Response(200, json={
            "embeddings": [{"values": [0.1, 0.2, 0.3, 0.4]} for _ in body["requests"]],
            "usageMetadata": {"totalTokenCount": len(body["requests"]) * 2},
        })

    emb = GeminiEmbedder(
        model="gemini-embedding-001", api_url="https://generativelanguage.googleapis.com",
        api_key="gem-key", dimension=4,
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    res = await emb.embed([f"text-{i}" for i in range(105)])
    assert len(calls) == 2
    assert len(calls[0][2]["requests"]) == 100 and len(calls[1][2]["requests"]) == 5
    assert calls[0][0] == "/v1beta/models/gemini-embedding-001:batchEmbedContents"
    assert calls[0][1] == "gem-key"
    assert calls[0][2]["requests"][0]["outputDimensionality"] == 4
    assert len(res.vectors) == 105 and res.tokens == 210

    bad_emb = GeminiEmbedder(
        model="gemini-embedding-001", api_url="https://generativelanguage.googleapis.com",
        api_key="gem-key", dimension=1536,
        client=httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, json={"embeddings": [{"values": [0.1, 0.2]}]}))),
    )
    with pytest.raises(LLMError, match="dimension"):
        await bad_emb.embed(["hello"])


async def test_routing_chat_and_build_models(monkeypatch, tmp_path):
    seen = []

    class _StubModel:
        def __init__(self, tag):
            self.tag = tag

        async def complete(self, req: ChatRequest) -> ChatResult:
            seen.append((self.tag, req.model))
            return ChatResult(data={}, usage=Usage(), model=req.model)

    router = RoutingChat(
        default_provider="gemini",
        anthropic_factory=lambda: _StubModel("anthropic"),
        gemini_factory=lambda: _StubModel("gemini"),
        openai_factory=lambda: _StubModel("openai"),
    )
    await router.complete(ChatRequest(model="claude-opus-5-5", system_blocks=[], user="u",
                                      schema={}))
    await router.complete(ChatRequest(model="gemini-2.5-pro", system_blocks=[], user="u",
                                      schema={}))
    await router.complete(ChatRequest(model="gpt-5.3-codex", system_blocks=[], user="u",
                                      schema={}))
    await router.complete(ChatRequest(model="gpt-5.1-codex-mini", system_blocks=[], user="u",
                                      schema={}))
    await router.complete(ChatRequest(model="codex-mini-latest", system_blocks=[], user="u",
                                      schema={}))
    await router.complete(ChatRequest(model="custom-model", system_blocks=[], user="u",
                                      schema={}))
    assert seen == [
        ("anthropic", "claude-opus-5-5"),
        ("gemini", "gemini-2.5-pro"),
        ("openai", "gpt-5.3-codex"),
        ("openai", "gpt-5.1-codex-mini"),
        ("openai", "codex-mini-latest"),
        ("gemini", "custom-model"),
    ]

    monkeypatch.setenv("GEMINI_API_KEY", "gem-key")
    chat_g, emb_g = build_models(Settings(llm_provider="gemini"))
    assert isinstance(chat_g, RoutingChat) and isinstance(emb_g, GeminiEmbedder)
    _, emb_o = build_models(Settings(llm_provider="anthropic"))
    assert isinstance(emb_o, HttpEmbedder)

    empty_secret = tmp_path / "embedding-api-key"
    empty_secret.write_text("")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-test")
    chat_o, emb_openai = build_models(
        Settings(llm_provider="openai", embedding_api_key_path=str(empty_secret))
    )
    assert isinstance(chat_o, RoutingChat) and isinstance(emb_openai, HttpEmbedder)
    assert emb_openai._key == "sk-openai-test"


def test_settings_openai_preset_and_overrides(monkeypatch):
    s = Settings(llm_provider="openai")
    assert s.review_model == "gpt-5.3-codex"
    assert s.summary_model == "gpt-5.1-codex-mini"
    assert s.agent_runner == "codex"
    assert s.agent_model == "gpt-5.1-codex-mini"
    assert s.embedding_model == "text-embedding-3-small"
    assert s.effective_embedding_provider == "openai"
    for codex_model in (
        "gpt-5.3-codex",
        "gpt-5.2-codex",
        "gpt-5.1-codex",
        "gpt-5.1-codex-max",
        "gpt-5.1-codex-mini",
        "gpt-5-codex",
        "codex-mini-latest",
    ):
        assert codex_model in s.pricing

    custom = Settings(
        llm_provider="openai",
        review_model="gpt-5.2-codex",
        summary_model="gpt-5.1-codex-mini",
        agent_runner="codex",
        agent_model="gpt-5.1-codex-max",
    )
    assert custom.review_model == "gpt-5.2-codex"
    assert custom.agent_model == "gpt-5.1-codex-max"

    monkeypatch.setenv("HARNESS_LLM_PROVIDER", "openai")
    monkeypatch.setenv("HARNESS_REVIEW_MODEL", "")
    monkeypatch.setenv("HARNESS_AGENT_MODEL", "")
    monkeypatch.setenv("HARNESS_AGENT_RUNNER", "")
    from_env = Settings()
    assert from_env.review_model == "gpt-5.3-codex"
    assert from_env.agent_model == "gpt-5.1-codex-mini"
    assert from_env.agent_runner == "codex"


async def test_openai_chat_request_usage_and_errors():
    import json

    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.url.path, req.headers.get("authorization"), json.loads(req.content)))
        return httpx.Response(200, json={
            "status": "completed",
            "model": "gpt-5.3-codex-2026-01-15",
            "output": [{
                "type": "message",
                "content": [{"type": "output_text", "text": '{"ok": true}'}],
            }],
            "usage": {
                "input_tokens": 1000,
                "input_tokens_details": {"cached_tokens": 800},
                "output_tokens": 25,
                "output_tokens_details": {"reasoning_tokens": 10},
            },
        })

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    chat = OpenAIChat(api_key="sk-test", client=client)
    req = ChatRequest(model="gpt-5.3-codex", system_blocks=["rubric", "", "repo"],
                      user="diff", schema={"type": "object", "additionalProperties": False},
                      max_tokens=4096, effort="high")
    result = await chat.complete(req)
    path, auth, body = seen[0]
    assert path == "/v1/responses"
    assert auth == "Bearer sk-test"
    assert body["model"] == "gpt-5.3-codex"
    assert body["instructions"] == "rubric\n\nrepo"
    assert body["input"] == "diff"
    assert body["max_output_tokens"] == 4096
    assert body["reasoning"] == {"effort": "high"}
    assert body["text"]["format"] == {
        "type": "json_schema",
        "name": "harness_output",
        "strict": True,
        "schema": {"type": "object", "additionalProperties": False},
    }
    assert result.data == {"ok": True}
    assert result.model == "gpt-5.3-codex-2026-01-15"
    assert (result.usage.input_tokens, result.usage.cached_input_tokens,
            result.usage.output_tokens, result.usage.thinking_tokens) == (1000, 800, 25, 10)

    def _err_chat(payload: dict) -> OpenAIChat:
        c = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _r: httpx.Response(200, json=payload)))
        return OpenAIChat(api_key="sk-test", client=c)

    with pytest.raises(LLMError, match="failed"):
        await _err_chat({"status": "failed", "error": {"message": "boom"}}).complete(req)
    with pytest.raises(LLMError, match="truncated"):
        await _err_chat({"status": "incomplete",
                         "incomplete_details": {"reason": "max_output_tokens"}}).complete(req)
    with pytest.raises(LLMError, match="refused"):
        await _err_chat({"status": "incomplete",
                         "incomplete_details": {"reason": "content_filter"}}).complete(req)
    with pytest.raises(LLMError, match="refused"):
        await _err_chat({"status": "completed", "output": [{
            "type": "message",
            "content": [{"type": "refusal", "refusal": "no"}],
        }]}).complete(req)
    with pytest.raises(LLMError, match="invalid JSON"):
        await _err_chat({"status": "completed", "output": [{
            "type": "message",
            "content": [{"type": "output_text", "text": "nope"}],
        }]}).complete(req)
    with pytest.raises(LLMError, match="OPENAI_API_KEY"):
        await OpenAIChat(api_key="").complete(req)


def test_settings_anthropic_split_and_partial_pricing_override(monkeypatch):
    from decimal import Decimal

    s = Settings()
    assert s.review_model == "claude-opus-5-5"
    assert s.agent_model == "claude-sonnet-5-5"
    assert s.summary_model == "claude-haiku-5-5"
    assert "claude-sonnet-5-5" in s.pricing

    monkeypatch.setenv(
        "HARNESS_PRICING",
        '{"gemini-4-neon":{"input":3.3,"cached_input":0.165,"output":16.5}}',
    )
    calibrated = Settings()
    assert calibrated.pricing["gemini-4-neon"].input == Decimal("3.3")
    assert calibrated.pricing["gemini-4-neon"].output == Decimal("16.5")
    assert "gemini-4-hydrogen" in calibrated.pricing
    assert "gemini-embedding-001" in calibrated.pricing
