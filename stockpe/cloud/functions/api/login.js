// /api/login：收 Google 登入元件給的 ID token，驗證後發登入憑證（HttpOnly cookie）。
import {json, ready, sameSite, verifyGoogle, makeSession} from '../lib/auth.js';
export async function onRequestPost({request, env}){
  if(!ready(env)) return json({error: '登入功能還沒設定好'}, 503);
  if(!sameSite(request)) return json({error: '不接受這個來源'}, 403);
  let b = {}; try { b = await request.json(); } catch(e) {}
  try {
    const user = await verifyGoogle(b.credential, env.GOOGLE_CLIENT_ID);
    return json({user: {email: user.email}}, 200, {'Set-Cookie': await makeSession(env, user)});
  } catch(e) {
    const m = String(e && e.message || e);
    return json({error: /[\u4e00-\u9fff]/.test(m) ? m : '登入資料格式不對，請再登入一次'}, 401);
  }
}
