# SportPass frontend on Cloudflare Pages

This Vite/React application is intended to deploy as a static site on
Cloudflare Pages. The backend remains in AWS; the browser calls the AWS Core
API and Cognito directly over HTTPS.

## Pages settings

- Root directory: `sportpass/frontend`
- Build command: `npm run build`
- Output directory: `dist`
- Node.js version: `22`
- Development custom domain: `dev.sportpassindia.com`

Required production environment variables:

```text
VITE_COGNITO_REGION=ap-south-1
VITE_COGNITO_USER_POOL_CLIENT_ID=<Core stack UserPoolClientId>
VITE_API_BASE_URL=<Core stack API Gateway endpoint>
```

`VITE_*` variables are embedded in browser JavaScript and are not secrets. Do
not put AWS credentials, Cashfree keys, ticket-signing secrets, WhatsApp
tokens, or Secrets Manager values here.

The public event directory calls `GET /events` on the Core API. It returns only
published event projections written during publication; it does not scan or
expose organizer-private event records. Existing drafts must be published after
this projection is introduced before they appear in the directory.

After the Core stack is deployed, copy `UserPoolClientId` from the stack
outputs and the Core API Gateway endpoint from API Gateway. Add the custom
domain through the Pages dashboard before creating or changing its DNS record.
