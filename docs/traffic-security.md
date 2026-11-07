# Traffic and security monitoring

The admin dashboard groups application signals by masked network source and fixed ten-minute window. Medium/high thresholds are 5/20 failed logins, 20/100 rate-limit responses, and 3/10 sensitive-path probes. A single 401/403 or crawler user agent is informational. These are investigation signals, not proof of compromise; shared networks and proxy configuration affect attribution. Unknown network identities are excluded from grouped alerts.

For Cloudflare coverage, set backend `CLOUDFLARE_ZONE_ID` and `CLOUDFLARE_ANALYTICS_TOKEN` using the deployment secret manager, then redeploy. Use a token scoped to the intended zone with Analytics Read permission. Do not put credentials in frontend variables. The admin-only edge endpoint reads the latest 100 sampled security events in the last 24 hours, caches for 60 seconds, masks IPs, and does not persist edge data. Plan access and sampling affect availability. Edge events are separate from application totals to avoid double counting. Missing credentials and upstream errors are shown explicitly.

Verify trusted proxy networks and visitor IP forwarding before using source groups to make blocking decisions. The application does not automatically block sources based on these alerts.

Provider reference: https://developers.cloudflare.com/analytics/graphql-api/tutorials/querying-firewall-events/

## Visitor attribution deployment checks

The container runs Uvicorn with `--no-proxy-headers`, so the application checks
its actual socket peer before accepting `CF-Connecting-IP`. Preserve this flag
in any platform start-command override. `FORWARDED_ALLOW_IPS` must not become a
second, independent client-address trust policy.

Before setting `TRUSTED_PROXY_CIDRS`, verify the immediate peer and the complete
CDN/platform proxy chain. Cloudflare ranges alone are insufficient if a hosting
proxy sits between Cloudflare and the application. Trust only verified peers
that strip or overwrite visitor-supplied identity headers and whose ingress
cannot bypass the intended edge controls. Never use `0.0.0.0/0` or `::/0`.
Keep the setting empty until these conditions are verified; the dashboard warning
is intentional. Validate two distinct visitor networks and a direct-origin request
with forged `CF-Connecting-IP` and `X-Forwarded-For` headers before relying on
source-based limits. Production middleware sets the canonical request scheme to HTTPS for generated
redirects, independently of forwarded headers. Production ingress must terminate
TLS; local/test environments retain their actual scheme.

Deployment follow-up: restrict direct-origin access using the hosting/CDN ingress
controls, preserving health checks and payment/communication webhooks. These
controls and trusted CIDRs cannot be inferred from this repository. Review
application and edge records for successful sensitive-path responses; inspect
content safely, because the frontend SPA fallback can return HTML with status 200.
The backend image uses explicit source copies and excludes `.env*` and `.git`;
do not add repository-root static serving or secret files to frontend public assets.

## Investigation panel rollout

Apply `alembic upgrade head` as the normal release step before deploying the
request-ID writer. Revision `0105_observability_request_id` is additive: existing
rows remain with a null request ID. Roll back application code before considering
its downgrade; keeping the extra nullable column is safe for the previous app.

The admin-only `/observability/health` and `/observability/events` routes expose
configuration state and bounded history. Search supports period, literal path,
masked source, signal, HTTP status and exact UUID request ID. Pagination is capped
at offset 10,000; narrow filters for larger investigations. Admin MFA enforcement
continues to apply. The diagnostic JSON contains the current page only, omits
paths/filter values and raw request data, and explicitly excludes sampled edge
data. Store exports securely. Deployed version comes from `RENDER_GIT_COMMIT` or
`APP_VERSION` when present, otherwise it is shown as unknown.

Verify upgrade on an isolated PostgreSQL branch before production rollout. Local
SQLite migration checks do not substitute for that release check.
