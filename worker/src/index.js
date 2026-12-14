const REPO = "umpu/perm-transport";
const WORKFLOW = "patrol.yml";
const REF = "main";
const API = `https://api.github.com/repos/${REPO}/actions`;

// Сколько минут считаем «прогон ещё живой». Патруль идёт ~60–70 с;
// берём с запасом, чтобы не наплодить очередь из параллельных запусков.
const RUNNING_GRACE_MIN = 6;

function ghHeaders(env) {
  return {
    Authorization: `Bearer ${env.GH_TOKEN}`,
    Accept: "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "perm-transport-cron-worker",
    "Content-Type": "application/json",
  };
}

async function api(env, path) {
  return fetch(`${API}${path}`, {
    headers: ghHeaders(env),
    signal: AbortSignal.timeout(10000),
  });
}

/**
 * Запускать новый прогон, только если предыдущий уже закончился.
 * GitHub у бесплатных аккаунтов не гарантирует порядок, а очередь из
 * зависших запусков съедает лимит и мешает данным.
 */
async function dispatch(env) {
  if (!env.GH_TOKEN) {
    console.error("GH_TOKEN is not configured");
    return;
  }

  let busy = false;
  try {
    const resp = await api(
      env,
      `/workflows/${WORKFLOW}/runs?per_page=5&status=in_progress`,
    );
    if (resp.ok) {
      const data = await resp.json();
      const cutoff = Date.now() - RUNNING_GRACE_MIN * 60 * 1000;
      busy = (data.workflow_runs || []).some(
        (r) => Date.parse(r.created_at) > cutoff,
      );
    } else {
      // не смогли проверить — лучше не запускать, чем плодить дубли
      console.error(`status check failed: ${resp.status}`);
      return;
    }
  } catch (err) {
    console.error(`status check error: ${err?.message ?? "unknown"}`);
    return;
  }

  if (busy) {
    console.log("предыдущий прогон ещё идёт — пропускаем");
    return;
  }

  let resp;
  try {
    resp = await fetch(`${API}/workflows/${WORKFLOW}/dispatches`, {
      method: "POST",
      headers: ghHeaders(env),
      body: JSON.stringify({ ref: REF }),
      signal: AbortSignal.timeout(10000),
    });
  } catch (err) {
    console.error(`dispatch request failed: ${err?.message ?? "unknown"}`);
    return;
  }

  if (!resp.ok) {
    const body = await resp.text();
    console.error(`dispatch rejected: ${resp.status} ${body.slice(0, 300)}`);
    return;
  }
  console.log(`dispatch ok: ${resp.status}`);
}

export default {
  async scheduled(controller, env, ctx) {
    ctx.waitUntil(dispatch(env));
  },

  async fetch(request, env) {
    if (request.method !== "GET") {
      return new Response("method not allowed\n", { status: 405 });
    }
    const configured = Boolean(env.GH_TOKEN);
    return new Response(
      `perm-transport cron worker: ${configured ? "configured" : "GH_TOKEN missing"}\n`,
      { status: 200, headers: { "content-type": "text/plain; charset=utf-8" } },
    );
  },
};
