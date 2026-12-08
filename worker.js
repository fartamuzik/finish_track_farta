// Бот «Сведение» — Cloudflare Worker: будильник + загрузка больших файлов.
// Переменные: TG_TOKEN, GH_TOKEN (Secret), GH_REPO (Text). Триггер: Cron * * * * *
export default {
  async scheduled(e, env, ctx) { ctx.waitUntil(check(env).then(r => console.log(r))); },
  async fetch(req, env) {
    const u = new URL(req.url);
    if (u.pathname === "/upload") return page(env);
    if (u.pathname === "/part" && req.method === "POST") return part(req, u, env);
    return new Response(await check(env));
  },
};

// страница кнопки «📦 Большой файл» лежит в репозитории (upload.html)
async function page(env) {
  const r = await fetch(`https://raw.githubusercontent.com/${env.GH_REPO.trim()}/main/upload.html`, { cf: { cacheTtl: 60 } });
  return new Response(r.body, { status: r.status, headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" } });
}

// кусок файла (до 19 МБ) → документом от бота в чат; ссылку подписал бот
async function part(req, u, env) {
  const [chat, sig] = (u.searchParams.get("t") || "").split(".");
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey("raw", enc.encode(env.TG_TOKEN.trim()), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const mac = [...new Uint8Array(await crypto.subtle.sign("HMAC", key, enc.encode("upload:" + chat)))];
  if (!/^\d+$/.test(chat || "") || sig !== mac.map(b => b.toString(16).padStart(2, "0")).join("").slice(0, 32))
    return Response.json({ ok: false, error: "ссылка не подходит — открой кнопку в боте заново" }, { status: 403 });
  const fd = new FormData();
  fd.append("chat_id", chat);
  fd.append("disable_notification", "true");
  fd.append("document", await req.blob(), (u.searchParams.get("name") || "part.bin").slice(0, 150));
  const t = await (await fetch(`https://api.telegram.org/bot${env.TG_TOKEN.trim()}/sendDocument`, { method: "POST", body: fd })).json();
  if (!t.ok) return Response.json({ ok: false, error: t.description, retry_after: (t.parameters || {}).retry_after }, { status: 502 });
  const doc = t.result.document || t.result.audio || t.result.video || {};
  return Response.json({ ok: true, mid: t.result.message_id, fid: doc.file_id });
}

async function check(env) {
  for (const k of ["TG_TOKEN", "GH_TOKEN", "GH_REPO"]) if (!env[k]) return "missing " + k;
  const t = await (await fetch(`https://api.telegram.org/bot${env.TG_TOKEN.trim()}/getUpdates?timeout=0&limit=1`)).json();
  if (!t.ok) return "telegram: " + t.description;
  if (!t.result.length) return "no new messages";
  const h = { Authorization: `Bearer ${env.GH_TOKEN.trim()}`, Accept: "application/vnd.github+json", "User-Agent": "mix-bot-trigger" };
  const base = `https://api.github.com/repos/${env.GH_REPO.trim()}/actions/workflows/mix.yml`;
  const runs = await (await fetch(`${base}/runs?per_page=5`, { headers: h })).json();
  for (const r of runs.workflow_runs || []) {
    if (r.status !== "completed") return "bot is running";
    if (Date.now() - Date.parse(r.created_at) < 90000) return "started less than 90s ago";
  }
  const d = await fetch(`${base}/dispatches`, { method: "POST", headers: h, body: JSON.stringify({ ref: "main" }) });
  return d.status === 204 ? "started the bot" : "github: " + d.status + " " + (await d.text());
}
