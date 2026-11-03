# Traffic and security monitoring

The admin dashboard groups application signals by masked network source and fixed ten-minute window. Medium/high thresholds are 5/20 failed logins, 20/100 rate-limit responses, and 3/10 sensitive-path probes. A single 401/403 or crawler user agent is informational. These are investigation signals, not proof of compromise; shared networks and proxy configuration affect attribution. Unknown network identities are excluded from grouped alerts.

For Cloudflare coverage, set backend `CLOUDFLARE_ZONE_ID` and `CLOUDFLARE_ANALYTICS_TOKEN` using the deployment secret manager, then redeploy. Use a token scoped to the intended zone with Analytics Read permission. Do not put credentials in frontend variables. The admin-only edge endpoint reads the latest 100 sampled security events in the last 24 hours, caches for 60 seconds, masks IPs, and does not persist edge data. Plan access and sampling affect availability. Edge events are separate from application totals to avoid double counting. Missing credentials and upstream errors are shown explicitly.

Verify trusted proxy networks and visitor IP forwarding before using source groups to make blocking decisions. The application does not automatically block sources based on these alerts.

Provider reference: https://developers.cloudflare.com/analytics/graphql-api/tutorials/querying-firewall-events/
