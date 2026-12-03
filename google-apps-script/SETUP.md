# Google Sheet setup: "Affiliate Signup Sheet" → "Affiliates 2026"

Once this is set up, every affiliate application is copied into your Google Sheet automatically. Status changes you make in the admin dashboard update the same row.

Setup takes about 10 minutes.

## 1. Add the script to your sheet

1. Open **Affiliate Signup Sheet** in Google Sheets.
2. Click **Extensions → Apps Script**.
3. Delete everything in `Code.gs` and paste in the full contents of [`Code.gs`](Code.gs) from this folder.
4. Click **Save** (the disk icon).

## 2. Set the secret key

The secret proves that a request really comes from your hub server.

1. Create a long random secret. On a Mac, in Terminal:
   ```bash
   python3 -c "import secrets; print(secrets.token_urlsafe(32))"
   ```
2. In Apps Script, open **Project Settings** (the gear icon) → **Script Properties** → **Add script property**:
   - Property: `WEBHOOK_SECRET`
   - Value: the secret you just created
3. Click **Save script properties**.

## 3. Format the sheet

1. Back in Apps Script, choose **`setupSheet`** in the function dropdown at the top, then click **Run**.
2. The first time, Google asks you to authorize the script: **Review permissions** → pick your account → **Advanced** → **Go to (project) (unsafe)** → **Allow**.
   - Google shows "unsafe" for every personal script it hasn't reviewed. This script only touches this one spreadsheet.
3. Go back to your sheet. **Affiliates 2026** now has:
   - a navy header with gold text,
   - banded rows,
   - a Status dropdown with a color for each status,
   - money, percent, and date formats.

Reload the sheet and you'll also see an **Affiliate Hub** menu, with *Set up / refresh formatting* and *Add a test row*.

## 4. Deploy it as a web app

1. In Apps Script, click **Deploy → New deployment**.
2. Click the gear next to "Select type" and choose **Web app**.
3. Set:
   - **Execute as:** *Me*
   - **Who has access:** *Anyone*
     - Your server isn't signed in to Google, so access must be "Anyone". The secret key is what keeps outsiders out.
4. Click **Deploy** and copy the **Web app URL**. It ends in `/exec`.

## 5. Connect the hub server

Add these two lines to the hub's `.env` file:

```
SHEETS_WEBHOOK_URL=https://script.google.com/macros/s/XXXXXXXX/exec
SHEETS_WEBHOOK_SECRET=the-same-secret-from-step-2
```

Restart the server (`python3 server.py`). The "Google Sheet sync is off" banner in the admin disappears.

## 6. Copy in existing applications (one time)

```bash
python3 server.py sync-sheet
```

This sends every application already in the hub. Re-running it updates existing rows instead of duplicating them.

## Columns

| Column | What it holds |
|---|---|
| App ID | The hub's application number. Rows are matched on this. |
| Submitted | When the person applied |
| Status | New · Under Review · Approved · Rejected · Onboarding · Active (color-coded) |
| Full Name, Email, Profile / Website | What the affiliate entered |
| Product, Product ID | The product they applied for |
| Price, Commission, Per Sale (est.) | The terms **at the moment they applied** |
| Consent Given | When they ticked the consent box |
| Last Updated | The last status change |
| Source | Website form |

## Good to know

- **The hub's database is the master record.** The sheet is a copy. If the sheet is unreachable, the application is still saved, and the admin dashboard shows "✕ Failed" next to it. Run `python3 server.py sync-sheet` later to fill in any gaps.
- **Edits in the sheet don't flow back** to the hub. Change statuses in the admin dashboard.
- **When you edit `Code.gs` later,** redeploy it: Deploy → Manage deployments → edit (✏️) → Version: *New version* → Deploy. The URL stays the same.
- **The sheet holds personal data** (names and emails). Share it only with people who need it.
