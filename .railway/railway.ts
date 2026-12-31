// The Railway project, written down: two services from one Dockerfile, plus settings that aren't secret.
// The database stays on Supabase. docs/DEPLOY.md explains the same thing click by click; nobody has to use
// this file. Railway reads it only when someone runs `railway config plan` / `railway config apply`
// (https://docs.railway.com/infrastructure-as-code, read 31 December 2026).
//
// preserve() = "typed in by hand on Railway, leave it alone". Never write a real value here.

import { defineRailway, github, preserve, project, service } from "railway/iac";

const source = github("omar230105409/medicue_backend", { branch: "main" });
const build = { builder: "DOCKERFILE", dockerfilePath: "Dockerfile" } as const;

const settings = {
  ENVIRONMENT: "production",
  CAMERA_MODE: "shadow",
  VISION_COUNTER: "onnx",
  VISION_MODEL_PATH: "computer_vision/models/model.onnx",
  // Two services don't share a disk, so photos go to Supabase Storage.
  STORAGE_BACKEND: "supabase",
  SNAPSHOT_BUCKET: "bottle-snapshots",
  PUSH_PROVIDER: preserve(),
  DATABASE_URL: preserve(),
  JWT_SECRET: preserve(),
  SUPABASE_URL: preserve(),
  SUPABASE_SERVICE_ROLE_KEY: preserve(),
  FCM_SERVICE_ACCOUNT_JSON: preserve(),
};

export default defineRailway(() => {
  const api = service("api", {
    source,
    build,
    // Only here, never on the worker: the schema is updated once, before the new version starts.
    preDeploy: "python -m scripts.migrate",
    healthcheck: "/health",
    healthcheckTimeout: 120,
    replicas: 1, // rate limits are counted in memory, per process
    deploy: { restartPolicyType: "ALWAYS", sleepApplication: false, drainingSeconds: 10 },
    env: {
      ...settings,
      // Login limits per visitor, from the X-Real-IP header that Railway sets (app/behind_proxy.py).
      // Don't use FORWARDED_ALLOW_IPS=* for this: a visitor could then fake a new address each time.
      APP_MODULE: "app.behind_proxy:app",
      GOOGLE_CLIENT_IDS: preserve(),
      BREVO_API_KEY: preserve(),
      EMAIL_FROM: preserve(),
    },
  });

  const worker = service("worker", {
    source,
    build,
    start: "python -m app.worker",
    replicas: 1, // exactly one
    deploy: { restartPolicyType: "ALWAYS", sleepApplication: false, drainingSeconds: 10 },
    env: settings,
  });

  return project("medicue", { resources: [api, worker] });
});
