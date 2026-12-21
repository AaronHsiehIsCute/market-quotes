// /api/watch（雲端版）：登入 Google 的人，自選清單存在 Cloudflare KV、跟著帳號走；
// 沒登入時回 {account: false}，網頁改用瀏覽器自己存的清單（web/common.js）。回傳格式和本機版 pe/server.py 相同，另加 account。
// POST {action: 'add' | 'remove', code} 或 {action: 'merge', codes: [...]}（登入時把瀏覽器裡的清單併進帳號）
import {json, ready, sameSite, readSession, loadList, saveList, knownCodes, today, MAX_ITEMS} from '../lib/auth.js';
export async function onRequest({request, env}){
  const s = ready(env) ? await readSession(request, env) : null;
  if(!s) return json({account: false, login: ready(env) ? env.GOOGLE_CLIENT_ID : null});
  let items = await loadList(env, s.sub);
  if(request.method === 'GET') return json({account: true, editable: true, user: {email: s.email}, items});
  if(request.method !== 'POST') return json({error: 'method not allowed'}, 405);
  if(!sameSite(request)) return json({account: true, error: '不接受這個來源'}, 403);
  let b = {}; try { b = await request.json(); } catch(e) {}
  const known = await knownCodes(request, env), code = String(b.code || '').trim();
  if(b.action === 'add'){
    if(!known.has(code)) return json({account: true, error: '找不到這檔股票'}, 404);
    if(!items.some(x => x.code === code)){
      if(items.length >= MAX_ITEMS) return json({account: true, error: `自選最多 ${MAX_ITEMS} 檔`}, 400);
      items.push({code, added: today()});
    }
  } else if(b.action === 'remove'){
    if(!items.some(x => x.code === code)) return json({account: true, error: '找不到這檔股票'}, 404);
    items = items.filter(x => x.code !== code);
  } else if(b.action === 'merge' && Array.isArray(b.items)){
    for(const x of b.items.slice(0, MAX_ITEMS)){
      const c = String(x && x.code || '');
      if(known.has(c) && !items.some(y => y.code === c) && items.length < MAX_ITEMS)
        items.push({code: c, added: Number.isInteger(x.added) ? x.added : today()});
    }
  } else return json({account: true, error: '不認得的操作'}, 400);
  await saveList(env, s.sub, items);
  return json({account: true, editable: true, user: {email: s.email}, code, items});
}
