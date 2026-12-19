/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** Build-time API base, used only when there is no /config.json. */
  readonly VITE_API_URL?: string;
  /** Build-time agent base, used only when there is no /config.json. */
  readonly VITE_AGENT_URL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
