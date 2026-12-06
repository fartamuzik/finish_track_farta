// Будильник бота «Сведение» (Cloudflare Worker): раз в минуту смотрит, есть ли новые сообщения
// боту, и если есть — запускает GitHub Actions. Переменные: TG_TOKEN, GH_TOKEN (Secret), GH_REPO (Text).
// Триггер: Settings → Triggers → Cron * * * * *
export default {
  async scheduled(e, env, ctx) { ctx.waitUntil(check(env).then(r => console.log(r))); },
  async fetch(req, env) { return new Response(await check(env)); },
};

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
