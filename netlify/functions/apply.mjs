/**
 * Netlify Function: POST /api/applications
 *
 * Validates an affiliate application and saves it to the Google Sheet through the
 * Apps Script web app. Replies 201 ONLY after the sheet confirms the row was saved,
 * so the form never shows "Your Application Is In!" for an application that was lost.
 *
 * Netlify environment variables (Site configuration → Environment variables):
 *   SHEETS_WEBHOOK_URL     the Apps Script web-app URL (ends in /exec)
 *   SHEETS_WEBHOOK_SECRET  same value as WEBHOOK_SECRET in the script's Script Properties
 */

export const config = { path: '/api/applications' };

const EMAIL_RE = /^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\.[A-Za-z]{2,24}$/;
const MAX_BODY = 16 * 1024;

// Best-effort, per-instance rate limit (5 per hour per IP). Netlify may run several instances.
const hits = new Map();
function limited(ip) {
  const now = Date.now(), recent = (hits.get(ip) || []).filter(t => now - t < 3600_000);
  if (recent.length >= 5) { hits.set(ip, recent); return true; }
  recent.push(now); hits.set(ip, recent);
  if (hits.size > 5000) hits.clear();
  return false;
}

// Product catalog: the same products.json the page uses (cached for 60s per instance).
let catalog = { at: 0, products: [] };
async function products(origin) {
  if (Date.now() - catalog.at < 60_000 && catalog.products.length) return catalog.products;
  const r = await fetch(new URL('/products.json', origin), { signal: AbortSignal.timeout(8000) });
  if (!r.ok) throw new Error('products.json HTTP ' + r.status);
  catalog = { at: Date.now(), products: (await r.json()).products || [] };
  return catalog.products;
}

const clean = (v, max) => (typeof v === 'string' ? v.replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/g, '').trim().slice(0, max) : '');
const validUrl = u => { if (!u) return true; try { const x = new URL(u); return /^https?:$/.test(x.protocol) && x.hostname.includes('.'); } catch { return false; } };
const json = (status, body) => new Response(JSON.stringify(body), {
  status, headers: { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' },
});
// 10-digit, roughly time-ordered application number (no database on Netlify).
const newId = () => Math.floor((Date.now() - Date.UTC(2026, 0, 1)) / 1000) * 100 + Math.floor(Math.random() * 100);

export default async (req, context) => {
  if (req.method !== 'POST') return json(405, { error: 'Method not allowed.' });

  const hook = process.env.SHEETS_WEBHOOK_URL || '', secret = process.env.SHEETS_WEBHOOK_SECRET || '';
  if (!hook.startsWith('https://script.google.com/') || !secret) {
    console.error('[apply] Missing or invalid SHEETS_WEBHOOK_URL / SHEETS_WEBHOOK_SECRET environment variables.');
    return json(503, { error: 'Applications are temporarily unavailable, so nothing was submitted. Please try again later.' });
  }
  if (!(req.headers.get('content-type') || '').includes('application/json')) return json(400, { error: 'Invalid request.' });
  const raw = await req.text();
  if (raw.length > MAX_BODY) return json(413, { error: 'Request too large.' });
  let d; try { d = JSON.parse(raw); } catch { return json(400, { error: 'Invalid request.' }); }
  if (!d || typeof d !== 'object') return json(400, { error: 'Invalid request.' });

  if (clean(d.nl_hp_field, 200)) return json(400, { error: 'Submission rejected.' });             // honeypot
  if (typeof d.elapsed_ms !== 'number' || d.elapsed_ms < 2500)
    return json(400, { error: 'That was quick! Please review your details and submit again.' });
  const ip = (context && context.ip) || req.headers.get('x-nf-client-connection-ip') || 'unknown';
  if (limited(ip)) return json(429, { error: 'Too many applications from this connection. Please try again later.' });

  const a = {
    full_name: clean(d.full_name, 100), email: clean(d.email, 254).toLowerCase(),
    profile_url: clean(d.profile_url, 300), product_id: clean(d.product_id, 50),
  };
  const fields = {};
  if (a.full_name.length < 2) fields.full_name = 'Please enter your full name.';
  if (!EMAIL_RE.test(a.email)) fields.email = 'Please enter a valid email address.';
  if (!validUrl(a.profile_url)) fields.profile_url = 'Please enter a full link starting with https://, or leave it empty.';
  if (d.consent !== true) fields.consent = 'Please agree so we can review your application.';

  let product;
  try { product = (await products(new URL(req.url).origin)).find(p => p.id === a.product_id); }
  catch (e) { console.error('[apply] Could not load products.json:', e); return json(503, { error: 'Applications are temporarily unavailable, so nothing was submitted. Please try again later.' }); }
  if (!product) fields.product_id = 'Please choose a product.';
  if (Object.keys(fields).length) return json(422, { error: 'Please check the highlighted fields.', fields });

  const now = new Date().toISOString();
  const application = {
    application_id: newId(), submitted_at: now, status: 'New',
    full_name: a.full_name, email: a.email, profile_url: a.profile_url,
    product_name: product.name, product_id: product.id,
    price: product.price_cents / 100, commission_rate: product.commission_bps / 10000, per_sale: product.gross_cents / 100,
    consent_at: now, updated_at: now, source: 'Website form (Netlify)',
  };

  try {
    // Apps Script replies with a redirect to the result; fetch follows it.
    const r = await fetch(hook, {
      method: 'POST', redirect: 'follow', signal: AbortSignal.timeout(20000),
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action: 'new_application', secret, application }),
    });
    const text = await r.text();
    let out; try { out = JSON.parse(text); } catch { out = { ok: false, error: 'non-JSON reply (check the web app access is "Anyone")' }; }
    if (out.ok) return json(201, { ok: true, product_name: product.name });
    console.error('[apply] Sheet rejected the application:', out.error, out.reason || '');
  } catch (e) {
    console.error('[apply] Sheet request failed:', e);
  }
  return json(502, { error: "We couldn't save your application right now, so nothing was submitted. Please try again in a few minutes." });
};
