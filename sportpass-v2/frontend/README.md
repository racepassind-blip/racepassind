# SportPass v2 frontend on Cloudflare Pages

This Vite/React application is intended to deploy as a static site on
Cloudflare Pages. The backend remains in AWS; the browser calls the AWS Core
API and Cognito directly over HTTPS.

## Pages settings

- Root directory: `sportpass-v2/frontend`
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

After the Core stack is deployed, copy `UserPoolClientId` from the stack
outputs and the Core API Gateway endpoint from API Gateway. Add the custom
domain through the Pages dashboard before creating or changing its DNS record.
