// Бот «Сведение» — Cloudflare Worker: будильник + большие файлы туда (/upload, /part) и обратно (/get).
// Переменные: TG_TOKEN, GH_TOKEN (Secret), GH_REPO (Text). Триггер: Cron * * * * *
export default {
  async scheduled(e, env, ctx) { ctx.waitUntil(check(env).then(r => console.log(r))); },
  async fetch(req, env, ctx) {
    const u = new URL(req.url);
    if (u.pathname === "/upload") return page(env);
    if (u.pathname === "/part" && req.method === "POST") return part(req, u, env);
    if (u.pathname === "/get") return get(u, env, ctx);
    return new Response(await check(env));
  },
};

// страница кнопки «📦 Большой файл» лежит в репозитории (upload.html)
async function page(env) {
  const r = await fetch(`https://raw.githubusercontent.com/${env.GH_REPO.trim()}/main/upload.html`, { cf: { cacheTtl: 60 } });
  return new Response(r.body, { status: r.status, headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" } });
}

async function sign(env, text) {
  const enc = new TextEncoder();
  const key = await crypto.subtle.importKey("raw", enc.encode(env.TG_TOKEN.trim()), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  const mac = [...new Uint8Array(await crypto.subtle.sign("HMAC", key, enc.encode(text)))];
  return mac.map(b => b.toString(16).padStart(2, "0")).join("").slice(0, 32);
}

// кусок файла (до 19 МБ) → документом от бота в чат; ссылку подписал бот
async function part(req, u, env) {
  const [chat, sig] = (u.searchParams.get("t") || "").split(".");
  if (!/^\d+$/.test(chat || "") || sig !== await sign(env, "upload:" + chat))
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

// ссылка «скачать WAV целиком»: бот разрезал мастер на куски по 19 МБ, здесь они склеиваются обратно
async function get(u, env, ctx) {
  const q = u.searchParams, p = q.get("p") || "", n = q.get("n") || "master.wav", size = Number(q.get("s"));
  if (!p || !size || q.get("k") !== await sign(env, ["get", p, n, size].join(":")))
    return new Response("Ссылка не подходит", { status: 403 });
  const tok = env.TG_TOKEN.trim(), urls = [];
  for (const fid of p.split(",")) {
    const r = await (await fetch(`https://api.telegram.org/bot${tok}/getFile?file_id=${encodeURIComponent(fid)}`)).json();
    if (!r.ok) return new Response("Файл больше недоступен — попроси бота свести заново", { status: 410 });
    urls.push(`https://api.telegram.org/file/bot${tok}/${r.result.file_path}`);
  }
  const { readable, writable } = new FixedLengthStream(size);
  ctx.waitUntil((async () => {
    for (const url of urls) await (await fetch(url)).body.pipeTo(writable, { preventClose: true });
    await writable.close();
  })());
  return new Response(readable, { headers: { "Content-Type": "audio/wav", "Content-Disposition": `attachment; filename*=UTF-8''${encodeURIComponent(n)}` } });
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
