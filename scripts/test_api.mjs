// The API of the gallery (/api/, served in production by the MCP server through the Worker: mcp/oda_mcp/api.py) as
// the local servers of the tests answer it (render.mjs, check_site.mjs). A site built with the Turnstile site key
// (deploy.yml, and ci.yml with a test key) asks GET /api/counts on every page: without this, the local server answers
// 404, which Chromium writes to the console as an error, and the checks fail. Counts are empty (no vote button shows a
// number other than 0); a POST answers 503, as a server without its database: the tests never vote.
// scripts/check_community.mjs simulates the API itself, with votes and reports.

export const EMPTY_COUNTS = JSON.stringify({ artifacts: {}, mine: [], threshold: 3 });

// Answers the request if it is for /api/; returns whether it did
export function fakeApi(req, res) {
  const path = new URL(req.url, 'http://x').pathname;
  if (!path.startsWith('/api/')) return false;
  if (path === '/api/counts' && (req.method === 'GET' || req.method === 'HEAD')) {
    res.writeHead(200, { 'content-type': 'application/json', 'cache-control': 'no-cache' });
    res.end(req.method === 'HEAD' ? undefined : EMPTY_COUNTS);
  } else {
    res.writeHead(503, { 'content-type': 'application/json', 'cache-control': 'no-store' });
    res.end('{"error":"no API in the tests"}');
  }
  return true;
}

// Turnstile (loaded by the Host at the display of every page with vote buttons, on a site built with the site key) is
// never asked from these tests: its script is answered empty, the Host then shows the votes without a challenge and the
// tests never vote. scripts/check_community.mjs simulates it.
export const noTurnstile = (ctx) => ctx.route('https://challenges.cloudflare.com/**', (route) => route.fulfill({ contentType: 'text/javascript', body: '' }));
