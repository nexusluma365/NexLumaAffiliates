# Nexus Luma — Affiliate Partner Hub

The evergreen affiliate recruitment hub for Nexus Luma LLC. It covers multiple products and brands, lets visitors apply for a specific product, and gives your team a private dashboard to review applications and manage products.

| Address | What it is | Who can see it |
|---|---|---|
| `/` | Hub page: catalog, commission explorer, application form | Everyone |
| `/admin` | Applications, Products, Team | Signed-in team members |

## Requirements

**Python 3.9 or newer.** That's all. The server uses only Python's standard library and SQLite, so there's nothing to install.

## Run it locally

```bash
cd nexus-luma-affiliate-hub
cp .env.example .env          # then edit .env
python3 server.py
```

To create the first owner account, either:

- set `BOOTSTRAP_OWNER_EMAIL` and `BOOTSTRAP_OWNER_PASSWORD` (12+ characters) in `.env` before the first start, then remove them afterward, **or**
- run `python3 server.py create-user you@yourdomain.com owner`. It asks for the password.

Then open http://127.0.0.1:8000 and sign in at http://127.0.0.1:8000/admin.

## Deploying on Netlify

Netlify hosts static sites plus small serverless functions. It can't run `server.py` or keep its database. On Netlify the hub runs like this:

| Piece | On Netlify |
|---|---|
| Website | `public/`, served as static files (see `netlify.toml`) |
| Product catalog | `public/products.json`, served at `/api/products` |
| Applications | `netlify/functions/apply.mjs`. It validates the form and saves each application to the Google Sheet. The form only shows success after the sheet confirms the save. |
| Admin | Your **Google Sheet** ("Affiliates 2026"). It has the color-coded Status dropdown. The Python admin dashboard only runs where `server.py` runs. |

**One-time setup in Netlify:** go to Site configuration → Environment variables and add:

- `SHEETS_WEBHOOK_URL`: your Apps Script web-app URL (ends in `/exec`)
- `SHEETS_WEBHOOK_SECRET`: the same value as `WEBHOOK_SECRET` in the script's Script Properties

Then click **Deploys → Trigger deploy**.

**When products change:** edit them in the local admin, then run

```bash
python3 server.py export-products   # rewrites public/products.json and copies product images
git add public && git commit -m "Update products" && git push
```

Netlify redeploys automatically after each push.

## Settings (`.env`)

Every setting is listed in [.env.example](.env.example). Secrets live only in `.env` or the server's environment and are never sent to the browser.

| Setting | Purpose |
|---|---|
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` | Your email provider. Any SMTP service works: Google Workspace, Microsoft 365, Postmark, SendGrid, Mailgun, Amazon SES. |
| `NOTIFY_EMAIL` | The inbox that receives a notice for every new application. |
| `PUBLIC_BASE_URL` | The site's public address, used in email links. |
| `PRIVACY_URL`, `TERMS_URL`, `PUBLIC_CONTACT_EMAIL` | Footer and form links. They appear automatically once set. |
| `COOKIE_SECURE=1` | Required in production over HTTPS. |
| `TRUST_PROXY=1` | Only when running behind your own reverse proxy. |

When something isn't configured, the dashboard says exactly which setting is missing. Nothing is faked. Applications are still saved without email, and each skipped or failed email is recorded on the application.

## How it works

- **Products** are managed in Admin → Products. You can add, edit, upload images, set onboarding links, and switch products on or off. The public catalog, commission explorer, and application dropdown all read the live product list.
- **Stable IDs.** Each product has a permanent ID, such as `prd_smartcredit`. Each application also saves the product's name, price, and commission rate at the time of applying. Renaming or repricing a product never changes past applications.
- **Proposed vs. verified rates.** A new rate shows publicly as "Proposed" until an admin ticks *Commission rate verified*. The three starting products are all *proposed*. Confirm each rate before launch.
- **Statuses:** New → Under Review → Approved → Onboarding → Active, plus Rejected. Every change is logged with who made it and when.
- **Onboarding emails.** On an approved application, click *Send onboarding email*. The email includes the product's onboarding link, says clearly that approval isn't an affiliate-platform registration, and repeats the disclosure rules. A successful send moves the application to Onboarding.
- **Success only when saved.** The form shows "Your Application Is In!" only after the server confirms the application is stored.

## Roles

| Role | Applications | Send emails / export | Products | Team |
|---|---|---|---|---|
| Reviewer | view + update status | — | view | — |
| Admin | ✓ | ✓ | add / edit | — |
| Owner | ✓ | ✓ | ✓ | add, change role, deactivate |

## Security

- Passwords are hashed (scrypt). Sessions are random tokens stored server-side as hashes, in `HttpOnly`, `SameSite=Strict` cookies.
- Admin write requests need a custom header plus a matching Origin, which blocks forged requests from other websites.
- Sign-in is rate-limited by connection and by account. Deactivating a user or changing their role signs them out everywhere.
- Every input is checked again on the server: email format, URL format (https only for product links), prices, and commission range (0.01–90%).
- **Spam protection:** a hidden trap field, a minimum time to fill in the form, a limit of 5 applications per hour per connection, and repeat applications for the same product are detected.
- Uploads are checked by their actual file contents (PNG, JPG, or WebP only, 5 MB max), given random names, and served from a fixed folder.
- `data/` (the database) and `uploads/` are created with owner-only permissions and are listed in `.gitignore`.

## Database

SQLite at `data/hub.db`. The full schema is in [schema.sql](schema.sql), and the server applies it automatically on start. Tables: `users`, `sessions`, `products`, `applications`, `application_events`, `email_log`.
Back up `data/hub.db` and `uploads/` regularly.

## Going live checklist

1. Set up an email provider in `.env` and send yourself a test onboarding email.
2. Publish a privacy policy and set `PRIVACY_URL`.
3. Verify every product's price and commission rate, then tick *Commission rate verified*.
4. Add an onboarding link and an image for each RentReady product.
5. Check the product is actually sold through the affiliate platform shown (e.g. ClickBank), so affiliate sales are tracked. smartcreditmethod.com currently checks out with Stripe.
6. Serve over HTTPS behind a reverse proxy (Caddy or Nginx) with `COOKIE_SECURE=1`.
