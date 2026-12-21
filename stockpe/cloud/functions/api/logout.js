// /api/logout：清掉登入憑證。
import {json, sameSite, clearSession} from '../lib/auth.js';
export async function onRequestPost({request}){
  if(!sameSite(request)) return json({error: '不接受這個來源'}, 403);
  return json({user: null}, 200, {'Set-Cookie': clearSession()});
}
