// Google 登入與自選清單的共用函式（Pages Functions 用；這個檔沒有 onRequest，不會變成網址）。
// 需要的設定（Cloudflare Pages 專案 stockpe → 設定）：
//   KV 綁定 WATCH（命名空間 stockpe-watch）：每個帳號一筆 u:<Google 帳號識別碼> → {items, updated}
//   機密 SESSION_KEY：簽登入憑證用（隨機產生，見 README「雲端版：Google 登入」）
//   機密 GOOGLE_CLIENT_ID：Google Cloud 建的「網頁應用程式」用戶端 ID
// 不存信箱以外的個資；信箱只放在使用者自己瀏覽器的登入憑證裡，用來顯示「已用 xxx 登入」。
const enc = new TextEncoder(), dec = new TextDecoder();
export const b64u = buf => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
export const unb64u = s => Uint8Array.from(atob(s.replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((s.length + 3) % 4)), c => c.charCodeAt(0));

export const json = (obj, status = 200, headers = {}) => new Response(JSON.stringify(obj), {status,
  headers: {'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store', ...headers}});

export const ready = env => !!(env.WATCH && env.SESSION_KEY && env.GOOGLE_CLIENT_ID);

// 改資料的請求只接受同一個網站送出的 JSON（別的網站沒辦法代為送出）
export function sameSite(request){
  const o = request.headers.get('Origin');
  return o === new URL(request.url).origin && (request.headers.get('Content-Type') || '').includes('application/json');
}

// ---- 登入憑證：base64url(JSON) + '.' + HMAC-SHA256，放在 HttpOnly cookie，180 天 ----
const COOKIE = 'sp', DAYS = 180;
const hmacKey = env => crypto.subtle.importKey('raw', enc.encode(env.SESSION_KEY), {name: 'HMAC', hash: 'SHA-256'}, false, ['sign', 'verify']);
export async function makeSession(env, user){
  const body = b64u(enc.encode(JSON.stringify({...user, exp: Date.now() + DAYS * 864e5})));
  const sig = b64u(await crypto.subtle.sign('HMAC', await hmacKey(env), enc.encode(body)));
  return `${COOKIE}=${body}.${sig}; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=${DAYS * 86400}`;
}
export const clearSession = () => `${COOKIE}=; Path=/; HttpOnly; Secure; SameSite=Lax; Max-Age=0`;
export async function readSession(request, env){
  if(!env.SESSION_KEY) return null;
  const m = new RegExp(`(?:^|;\\s*)${COOKIE}=([\\w-]+)\\.([\\w-]+)`).exec(request.headers.get('Cookie') || '');
  if(!m) return null;
  try {
    if(!await crypto.subtle.verify('HMAC', await hmacKey(env), unb64u(m[2]), enc.encode(m[1]))) return null;
    const s = JSON.parse(dec.decode(unb64u(m[1])));
    return s.sub && s.exp > Date.now() ? s : null;
  } catch(e) { return null; }
}

// ---- 驗證 Google 登入元件給的 ID token（RS256，Google 公開金鑰） ----
let certs = null, certsAt = 0;
async function googleKeys(force){
  if(!certs || force || Date.now() - certsAt > 3600e3){
    const r = await fetch('https://www.googleapis.com/oauth2/v3/certs');
    if(!r.ok) throw new Error('Google 金鑰抓不到');
    certs = (await r.json()).keys; certsAt = Date.now();
  }
  return certs;
}
export async function verifyGoogle(token, clientId){
  const [h, p, s] = String(token || '').split('.');
  if(!h || !p || !s) throw new Error('登入資料格式不對');
  const head = JSON.parse(dec.decode(unb64u(h)));
  if(head.alg !== 'RS256') throw new Error('登入資料格式不對');
  let jwk = (await googleKeys()).find(k => k.kid === head.kid);
  if(!jwk) jwk = (await googleKeys(true)).find(k => k.kid === head.kid);   // Google 換金鑰了
  if(!jwk) throw new Error('登入資料的金鑰不對');
  const key = await crypto.subtle.importKey('jwk', {kty: jwk.kty, n: jwk.n, e: jwk.e, alg: 'RS256', ext: true},
    {name: 'RSASSA-PKCS1-v1_5', hash: 'SHA-256'}, false, ['verify']);
  if(!await crypto.subtle.verify('RSASSA-PKCS1-v1_5', key, unb64u(s), enc.encode(h + '.' + p))) throw new Error('登入資料簽章不對');
  const c = JSON.parse(dec.decode(unb64u(p))), now = Date.now() / 1000;
  if(!['accounts.google.com', 'https://accounts.google.com'].includes(c.iss)) throw new Error('不是 Google 發的登入資料');
  if(c.aud !== clientId) throw new Error('登入資料不是給這個網站的');
  if(!(c.exp > now - 60)) throw new Error('登入資料過期了，請再登入一次');
  if(!c.sub) throw new Error('登入資料缺少帳號');
  return {sub: c.sub, email: c.email_verified ? c.email : ''};
}

// ---- 自選清單 ----
export const MAX_ITEMS = 300;
export const listKey = sub => 'u:' + sub;
export async function loadList(env, sub){
  const v = await env.WATCH.get(listKey(sub), 'json');
  return v && Array.isArray(v.items) ? v.items : [];
}
// 清單清空就整筆刪掉（隱私權說明 /privacy：移除全部自選＝刪除帳號資料）
export const saveList = (env, sub, items) => items.length
  ? env.WATCH.put(listKey(sub), JSON.stringify({items, updated: Date.now()})) : env.WATCH.delete(listKey(sub));
let codes = null, codesAt = 0;
export async function knownCodes(request, env){
  if(!codes || Date.now() - codesAt > 6 * 3600e3){
    const r = await env.ASSETS.fetch(new URL('/data/names.json', request.url));
    codes = new Set((await r.json()).map(x => x[0])); codesAt = Date.now();
  }
  return codes;
}
export const today = () => +new Date(Date.now() + 8 * 3600e3).toISOString().slice(0, 10).replace(/-/g, '');
