/**
 * Product identity. Override at build time with VITE_BRAND_NAME / VITE_BRAND_TAGLINE /
 * VITE_LEGAL_TERMS_URL / VITE_LEGAL_PRIVACY_URL / VITE_STATUS_URL / VITE_DOCS_URL.
 */
const env = import.meta.env;

export const BRAND = {
  name: (env.VITE_BRAND_NAME as string | undefined) || "AgentHarness",
  tagline:
    (env.VITE_BRAND_TAGLINE as string | undefined) ||
    "Autonomous code review and coding agents for your GitHub organization",
  termsUrl: (env.VITE_LEGAL_TERMS_URL as string | undefined) || null,
  privacyUrl: (env.VITE_LEGAL_PRIVACY_URL as string | undefined) || null,
  statusUrl: (env.VITE_STATUS_URL as string | undefined) || null,
  docsUrl: (env.VITE_DOCS_URL as string | undefined) || null,
  supportEmail: (env.VITE_SUPPORT_EMAIL as string | undefined) || null,
};

export const BUILD = {
  version: (env.VITE_APP_VERSION as string | undefined) || __APP_VERSION__,
  commit: (env.VITE_GIT_SHA as string | undefined) || __GIT_SHA__,
  builtAt: __BUILD_TIME__,
};
