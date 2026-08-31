# FreshApply Command Centre

Local-only Vinext/React UI for the FreshApply Vietnam MVP. It runs on `127.0.0.1:8766` behind exact same-origin BFF routes; the Python API token is server-only.

```powershell
npm ci
npm run dev
npm run lint
npm test
```

The daily entry point is run from the repository root:

```powershell
freshapply ui --config config.json
```

Motion follows the OS preference and can be reduced or disabled in **Hệ thống**. Scan and resume progress comes from persisted backend events; the UI does not synthesize progress percentages or auto-accept resume changes.
