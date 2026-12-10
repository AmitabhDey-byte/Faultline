# Run the paid Faultline service

The Worker hosts prepaid diagnostic inference. D1 stores orders, a hash of each installation's access token and credit balances. Hyperswitch supplies hosted checkout restricted to UPI Intent and UPI QR. Faultline asks Hyperswitch to check the processor when the payer runs `faultline cloud status`. It verifies the payment ID, INR amount, captured amount and UPI method before activating credits. [Hyperswitch payment links](https://github.com/juspay/hyperswitch-docs/tree/main/integration-guide/payment-experience/payment/payment-links) · [Hyperswitch UPI support](https://hyperswitch.io/blog/hyperswitch-s-connector-diversity-that-adapts-to-every-business-needs)

## Set up payments

Run a compatible Hyperswitch v1 instance or use a managed Hyperswitch environment. Create a business profile with hosted payment links and enable an INR connector for UPI Intent or UPI QR. Hyperswitch Prism documents both methods for Paytm and PhonePe. On a self-hosted instance, enable the connector service used by your chosen processor. Keep sandbox and production credentials and databases separate. Check which methods the hosted link shows in your merchant profile. [Paytm connector](https://github.com/juspay/hyperswitch-prism/blob/main/docs-generated/connectors/paytm.md) · [PhonePe connector](https://github.com/juspay/hyperswitch-prism/blob/main/docs-generated/connectors/phonepe.md) · [Paytm merchant pricing](https://business.paytmpayments.com/pricing)

Self-hosting the open-source orchestrator leaves hosting and processing costs to the operator. Confirm your gateway, platform and settlement fees with the merchant provider. Set the credit-pack price in paise and the number of diagnostics included. Use the settlement terms and inference cost of your accounts to choose the pack.

## Configure and deploy the Worker

From `server/`, create a D1 database and copy the example configuration.

~~~bash
npx --yes wrangler@4 d1 create faultline-credits
cp wrangler.example.toml wrangler.toml
~~~

In `wrangler.toml`, set these values before deployment.

| Setting | Value |
| --- | --- |
| `database_id` | ID returned by the D1 creation command |
| `MODEL` | Workers AI model. The example selects Gemma 4 26B A4B. |
| `HYPERSWITCH_URL` | HTTPS origin of the Hyperswitch v1 API |
| `HYPERSWITCH_CHECKOUT_ORIGIN` | Exact HTTPS origin of the hosted payment links for that profile |
| `HYPERSWITCH_PROFILE_ID` | Business profile with hosted UPI checkout |
| `PACK_PRICE_PAISE` | Positive integer amount charged in INR minor units |
| `PACK_CREDITS` | Positive integer number of successful diagnoses per payment |

Create the database schema and set the Hyperswitch merchant API key as a Worker secret. Wrangler prompts for the value.

~~~bash
npx --yes wrangler@4 d1 migrations apply DB --remote
npx --yes wrangler@4 secret put HYPERSWITCH_API_KEY
npx --yes wrangler@4 deploy
~~~

Use the deployed HTTPS origin as the client's `cloud_url`. Operators should set an edge rate limit on `POST /v1/checkouts` before opening public checkout. [D1 setup](https://developers.cloudflare.com/d1/get-started/) · [Worker secrets](https://developers.cloudflare.com/workers/configuration/secrets/) · [Workers AI model](https://developers.cloudflare.com/workers-ai/models/gemma-4-26b-a4b-it/)

## Verify before taking real payments

1. Start with the sandbox payment profile and an isolated Cloudflare deployment. Exercise the hosted UPI link from a mobile device.
2. Confirm an unpaid checkout grants zero credits. Complete the test payment and run `faultline cloud status` to claim the expected balance. Run it again to check the same payment cannot grant another pack.
3. Run one diagnosis and check that the balance falls by one. Compare the charge, balance and order ID with the payment dashboard.

Local tests use SQLite and mock Hyperswitch and Workers AI.

~~~bash
node --test worker.test.mjs
npx --yes wrangler@4 deploy --dry-run --config wrangler.example.toml
~~~

Each diagnosis reserves a credit before inference. A model error or invalid response returns the credit. If infrastructure interrupts execution around inference, reconcile the usage and order in D1. The Worker stores balances and payment IDs, so operators can reconcile refunds and disputes against the processor dashboard. Refunds, dispute handling, and token recovery are operator tasks. Keep the D1 database backed up and protect private client tokens.
