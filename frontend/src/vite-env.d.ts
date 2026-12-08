/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** "1" when built for the AWS-hosted deployment (scripts/deploy_site.py). */
  readonly VITE_APEX_HOSTED?: string;
}
