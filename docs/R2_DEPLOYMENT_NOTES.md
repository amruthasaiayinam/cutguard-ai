# Cloudflare R2 preparation

CutGuard keeps its working local media flow by default.  The optional R2
adapter is intentionally disabled until deployment secrets are configured:

```text
CUTGUARD_OBJECT_STORE=r2
R2_ENDPOINT=https://<account-id>.r2.cloudflarestorage.com
R2_BUCKET=cutguard-private-beta
R2_ACCESS_KEY_ID=<server-only value>
R2_SECRET_ACCESS_KEY=<server-only value>
```

The server/worker is the only component that may receive the R2 credentials.
It must upload objects using the tenant-scoped `private/<user>/<campaign>/...`
key structure, validate campaign ownership through Supabase before generating a
download, and provide a download using a short-lived presigned URL.  The Streamlit
browser session must never contain an R2 secret or bucket-wide access token.

No R2 account, bucket, API token, upload, or charge has been created by this
preparation step.  A Cloudflare account login and the user's approval will be
required before this adapter can be enabled in a deployment.
## Private beta guardrails

- `cutguard-private-beta` remains private: no public bucket or browser-held R2 keys.
- The Streamlit server writes each asset below `private/{owner}/{campaign}/{asset}/` and uses a server-side, short-lived signed URL only when an authenticated creator requests a download.
- Each file is limited to 512 MB by default; each creator has 2 GB, and the entire beta has a 5 GB storage ceiling enforced both in the app and PostgreSQL.
- Configure an R2 lifecycle rule to delete all private objects after 7 days. On the creator's next authenticated visit, CutGuard removes the matching expired asset records; recovery clips are subject to the same retention period.
