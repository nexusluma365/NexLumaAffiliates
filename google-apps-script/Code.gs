/**
 * Nexus Luma — Affiliate Signup Sheet sync
 * ------------------------------------------------------------
 * Paste this whole file into the sheet's Apps Script editor
 * (Extensions → Apps Script), replacing what's there.
 *
 * What it does
 *  • setupSheet()  – formats the "Affiliates 2026" tab: navy/gold header,
 *                    banded rows, money/percent/date formats, a Status
 *                    dropdown, and a color for every status.
 *  • doPost(e)     – receives applications from the Nexus Luma hub server
 *                    and adds them as rows; also updates a row's Status
 *                    when you change it in the hub's admin dashboard.
 *
 * Security
 *  • Every request must carry the shared secret stored in Script Properties
 *    (WEBHOOK_SECRET). Only the hub *server* knows it; it is never on the website.
 *  • Text that starts with = + - @ is stored as plain text (no formula injection).
 */

const SHEET_NAME = 'Affiliates 2026';

// Column layout. Change labels freely; keep the keys.
const COLUMNS = [
  { key: 'application_id', label: 'App ID',              width: 70  },
  { key: 'submitted_at',   label: 'Submitted',           width: 140 },
  { key: 'status',         label: 'Status',              width: 140 },
  { key: 'full_name',      label: 'Full Name',           width: 170 },
  { key: 'email',          label: 'Email',               width: 230 },
  { key: 'profile_url',    label: 'Profile / Website',   width: 230 },
  { key: 'product_name',   label: 'Product',             width: 240 },
  { key: 'product_id',     label: 'Product ID',          width: 150 },
  { key: 'price',          label: 'Price',               width: 90  },
  { key: 'commission',     label: 'Commission',          width: 100 },
  { key: 'per_sale',       label: 'Per Sale (est.)',     width: 115 },
  { key: 'consent_at',     label: 'Consent Given',       width: 140 },
  { key: 'updated_at',     label: 'Last Updated',        width: 140 },
  { key: 'source',         label: 'Source',              width: 120 },
];

// Status colors match the hub's admin dashboard.
const STATUSES = {
  'New':          { bg: '#F2E9D6', fg: '#7A5E2E' },
  'Under Review': { bg: '#E8EEF8', fg: '#2F4F86' },
  'Approved':     { bg: '#E4F2E7', fg: '#22693A' },
  'Rejected':     { bg: '#F6E6E4', fg: '#9A2A22' },
  'Onboarding':   { bg: '#EFE7F7', fg: '#5C3D8A' },
  'Active':       { bg: '#0A1D47', fg: '#E2C68E' },
};

const COLORS = {
  headerBg: '#0A1D47', headerFg: '#E2C68E',
  band1: '#FFFFFF', band2: '#F4F6FB',
  border: '#D9DFEC', text: '#1E293B',
};

/* ============================ MENU ============================ */

function onOpen() {
  SpreadsheetApp.getUi()
    .createMenu('Affiliate Hub')
    .addItem('Set up / refresh formatting', 'setupSheet')
    .addItem('Add a test row', 'addTestRow')
    .addSeparator()
    .addItem('Show webhook secret status', 'showSecretStatus')
    .addToUi();
}

/* ============================ SETUP ============================ */

function setupSheet() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sh = ss.getSheetByName(SHEET_NAME) || ss.insertSheet(SHEET_NAME);
  const n = COLUMNS.length;

  // Header row
  const header = sh.getRange(1, 1, 1, n);
  header.setValues([COLUMNS.map(c => c.label)])
    .setBackground(COLORS.headerBg).setFontColor(COLORS.headerFg)
    .setFontWeight('bold').setFontSize(10).setFontFamily('Inter')
    .setVerticalAlignment('middle').setHorizontalAlignment('left')
    .setWrap(false);
  sh.setRowHeight(1, 38);
  sh.setFrozenRows(1);
  sh.setFrozenColumns(1);
  COLUMNS.forEach((c, i) => sh.setColumnWidth(i + 1, c.width));

  // Body defaults (whole data area)
  const maxRows = Math.max(sh.getMaxRows(), 500);
  if (sh.getMaxRows() < maxRows) sh.insertRowsAfter(sh.getMaxRows(), maxRows - sh.getMaxRows());
  const body = sh.getRange(2, 1, maxRows - 1, n);
  body.setFontFamily('Inter').setFontSize(10).setFontColor(COLORS.text).setVerticalAlignment('middle');

  // Number / date formats
  fmt_(sh, 'submitted_at', 'yyyy-mm-dd h:mm am/pm');
  fmt_(sh, 'consent_at',   'yyyy-mm-dd h:mm am/pm');
  fmt_(sh, 'updated_at',   'yyyy-mm-dd h:mm am/pm');
  fmt_(sh, 'price',        '$#,##0.00');
  fmt_(sh, 'per_sale',     '$#,##0.00');
  fmt_(sh, 'commission',   '0.##%');
  col_(sh, 'application_id').setHorizontalAlignment('center');
  col_(sh, 'status').setHorizontalAlignment('center').setFontWeight('bold');

  // Banded rows (remove old banding first so re-running is safe)
  sh.getBandings().forEach(b => b.remove());
  sh.getRange(1, 1, maxRows, n).applyRowBanding(SpreadsheetApp.BandingTheme.LIGHT_GREY, true, false)
    .setHeaderRowColor(COLORS.headerBg)
    .setFirstRowColor(COLORS.band1)
    .setSecondRowColor(COLORS.band2);

  // Status dropdown
  const statusRange = col_(sh, 'status');
  statusRange.setDataValidation(
    SpreadsheetApp.newDataValidation()
      .requireValueInList(Object.keys(STATUSES), true)
      .setAllowInvalid(false)
      .build());

  // One color per status (conditional formatting on the Status column)
  const rules = sh.getConditionalFormatRules().filter(r =>
    !r.getRanges().some(rg => rg.getColumn() === colIndex_('status')));
  Object.entries(STATUSES).forEach(([label, c]) => {
    rules.push(SpreadsheetApp.newConditionalFormatRule()
      .whenTextEqualTo(label)
      .setBackground(c.bg).setFontColor(c.fg).setBold(true)
      .setRanges([statusRange]).build());
  });
  sh.setConditionalFormatRules(rules);

  // Thin outer border under the header
  header.setBorder(null, null, true, null, null, null, COLORS.headerFg, SpreadsheetApp.BorderStyle.SOLID_MEDIUM);

  // Tidy: hide gridlines, drop unused columns
  sh.setHiddenGridlines(true);
  if (sh.getMaxColumns() > n) sh.deleteColumns(n + 1, sh.getMaxColumns() - n);

  SpreadsheetApp.getActive().toast('Affiliates 2026 is formatted and ready.', 'Affiliate Hub', 5);
}

/* ============================ WEBHOOK ============================ */

function doPost(e) {
  try {
    const body = JSON.parse((e && e.postData && e.postData.contents) || '{}');
    const auth = secretCheck_(body.secret);
    if (auth !== 'ok') return json_({ ok: false, error: 'unauthorized', reason: auth });

    const lock = LockService.getScriptLock();
    lock.waitLock(20000);
    try {
      const sh = sheet_();
      if (body.action === 'new_application') return json_(upsertApplication_(sh, body.application || {}));
      if (body.action === 'status_update')   return json_(updateStatus_(sh, body));
      return json_({ ok: false, error: 'unknown action' });
    } finally {
      lock.releaseLock();
    }
  } catch (err) {
    return json_({ ok: false, error: String(err && err.message || err) });
  }
}

// Visiting the web-app URL in a browser shows a harmless status message.
function doGet() {
  return json_({ ok: true, service: 'Nexus Luma affiliate sheet sync', sheet: SHEET_NAME });
}

/* ============================ ROW LOGIC ============================ */

function upsertApplication_(sh, a) {
  const id = Number(a.application_id);
  if (!id) return { ok: false, error: 'missing application_id' };
  const row = buildRow_(a);
  const existing = findRowById_(sh, id);
  if (existing) {
    sh.getRange(existing, 1, 1, row.length).setValues([row]);   // re-sync, no duplicates
    return { ok: true, row: existing, updated: true };
  }
  sh.appendRow(row);
  return { ok: true, row: sh.getLastRow(), created: true };
}

function updateStatus_(sh, body) {
  const id = Number(body.application_id);
  const status = String(body.status || '');
  if (!id || !STATUSES[status]) return { ok: false, error: 'bad id or status' };
  const r = findRowById_(sh, id);
  if (!r) return { ok: false, error: 'row not found', application_id: id };
  sh.getRange(r, colIndex_('status')).setValue(status);
  sh.getRange(r, colIndex_('updated_at')).setValue(toDate_(body.updated_at) || new Date());
  return { ok: true, row: r };
}

function buildRow_(a) {
  const v = {
    application_id: Number(a.application_id),
    submitted_at:   toDate_(a.submitted_at),
    status:         STATUSES[a.status] ? a.status : 'New',
    full_name:      safe_(a.full_name),
    email:          safe_(a.email),
    profile_url:    safe_(a.profile_url),
    product_name:   safe_(a.product_name),
    product_id:     safe_(a.product_id),
    price:          num_(a.price),
    commission:     num_(a.commission_rate),          // 0.5 = 50%
    per_sale:       num_(a.per_sale),
    consent_at:     toDate_(a.consent_at),
    updated_at:     toDate_(a.updated_at) || new Date(),
    source:         safe_(a.source || 'Website form'),
  };
  return COLUMNS.map(c => (v[c.key] === undefined || v[c.key] === null) ? '' : v[c.key]);
}

function findRowById_(sh, id) {
  const last = sh.getLastRow();
  if (last < 2) return 0;
  const hit = sh.getRange(2, colIndex_('application_id'), last - 1, 1)
    .createTextFinder(String(id)).matchEntireCell(true).findNext();
  return hit ? hit.getRow() : 0;
}

/* ============================ HELPERS ============================ */

function sheet_() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  let sh = ss.getSheetByName(SHEET_NAME);
  if (!sh) { setupSheet(); sh = ss.getSheetByName(SHEET_NAME); }
  if (sh.getRange(1, 1).getValue() !== COLUMNS[0].label) setupSheet();
  return sh;
}

function colIndex_(key) { return COLUMNS.findIndex(c => c.key === key) + 1; }
function col_(sh, key)  { return sh.getRange(2, colIndex_(key), Math.max(sh.getMaxRows() - 1, 1), 1); }
function fmt_(sh, key, pattern) { col_(sh, key).setNumberFormat(pattern); }

function safe_(v) {
  const s = (v === undefined || v === null) ? '' : String(v).slice(0, 500);
  return /^[=+\-@\t\r]/.test(s) ? "'" + s : s;   // stop spreadsheet formula injection
}
function num_(v) { const n = Number(v); return isFinite(n) ? n : ''; }
function toDate_(v) { if (!v) return ''; const d = new Date(v); return isNaN(d.getTime()) ? '' : d; }

// Returns 'ok', 'secret_not_set' (nothing saved in Script Properties) or 'secret_mismatch'.
function secretCheck_(given) {
  const expected = String(PropertiesService.getScriptProperties().getProperty('WEBHOOK_SECRET') || '')
    .trim().replace(/^["']|["']$/g, '');               // forgive stray spaces / quotes when pasting
  if (!expected) return 'secret_not_set';
  given = typeof given === 'string' ? given.trim() : '';
  if (given.length !== expected.length) return 'secret_mismatch';
  let diff = 0;
  for (let i = 0; i < expected.length; i++) diff |= expected.charCodeAt(i) ^ given.charCodeAt(i);
  return diff === 0 ? 'ok' : 'secret_mismatch';
}

function json_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

/* ============================ TOOLS ============================ */

function addTestRow() {
  const now = new Date().toISOString();
  upsertApplication_(sheet_(), {
    application_id: 999999, submitted_at: now, status: 'New', full_name: 'Test Applicant',
    email: 'test@example.com', profile_url: 'https://example.com', product_name: 'Smart Credit Method',
    product_id: 'prd_smartcredit', price: 97, commission_rate: 0.5, per_sale: 48.5,
    consent_at: now, updated_at: now, source: 'Test row (safe to delete)',
  });
  SpreadsheetApp.getActive().toast('Test row added (App ID 999999). Delete it when you like.', 'Affiliate Hub', 5);
}

function showSecretStatus() {
  const v = String(PropertiesService.getScriptProperties().getProperty('WEBHOOK_SECRET') || '').trim();
  const set = !!v;
  SpreadsheetApp.getUi().alert(set
    ? 'WEBHOOK_SECRET is set (' + v.length + ' characters; the hub\'s secret is 43). The hub server can send applications.'
    : 'WEBHOOK_SECRET is NOT set.\n\nProject Settings (gear icon) → Script Properties → Add property:\nWEBHOOK_SECRET = the same value as SHEETS_WEBHOOK_SECRET in the hub .env file.');
}
