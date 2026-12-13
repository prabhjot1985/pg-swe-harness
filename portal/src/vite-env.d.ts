/// <reference types="vite/client" />

declare const __APP_VERSION__: string;
declare const __GIT_SHA__: string;
declare const __BUILD_TIME__: string;

interface ImportMetaEnv {
  readonly VITE_BRAND_NAME?: string;
  readonly VITE_BRAND_TAGLINE?: string;
  readonly VITE_LEGAL_TERMS_URL?: string;
  readonly VITE_LEGAL_PRIVACY_URL?: string;
  readonly VITE_STATUS_URL?: string;
  readonly VITE_DOCS_URL?: string;
  readonly VITE_SUPPORT_EMAIL?: string;
  readonly VITE_APP_VERSION?: string;
  readonly VITE_GIT_SHA?: string;
}
