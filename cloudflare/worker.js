// Deployed by Terraform, in unytics/terraform (cloudflare/opendata.tf: Worker opendata-mcp-router, routes
// opendata.unytics.io/mcp* and opendata.unytics.io/api/*, binding MCP_ORIGIN, compatibility date 2025-06-01), from this file at the commit pinned
// there: a change here is published only when that pinned commit is changed in unytics/terraform. No workflow of
// this repository deploys it, and this repository holds no Cloudflare token.
//
// Cloudflare Worker in front of opendata.unytics.io (routes opendata.unytics.io/mcp* and opendata.unytics.io/api/*):
// - /mcp and every path under it (/mcp/, /mcp/health...) are forwarded to the MCP server on Cloud Run (MCP_ORIGIN,
//   its *.run.app URL, given by Terraform). The path is kept as is: the server is served under /mcp
//   (PUBLIC_URL=https://opendata.unytics.io/mcp). Method, headers, body and query string are passed on; the answer
//   is streamed back as it comes (Server-Sent Events included), never buffered.
// - /api/ and every path under it (votes, reports and counts of the gallery: mcp/oda_mcp/api.py) go to the same
//   service, the same way.
// - any other path the routes cover (/mcpfoo, /mcp-something, /apifoo) is not the server: it goes on to the static
//   site (GitHub Pages) untouched. Paths outside the routes never reach the Worker.
//
// Cloudflare keeps nothing the server answers, but GET /api/counts: a fetch() from a Worker reads through the cache of
// the zone, under the URL of the service (*.run.app), with the zone's cache rules. Every forwarded request bypasses
// that cache (NO_EDGE_CACHE) and its answer is sent with Cache-Control: no-store; GET /api/counts alone (the same for
// everyone, no query string) is kept 60 s at the edge (EDGE_CACHE_COUNTS, set here: the cache rules of the zone do
// not decide it) and sent to browsers with Cache-Control: no-cache (COUNTS_BROWSER), so that they ask again at each
// visit and get the copy of the edge. Not max-age=60: the Browser Cache TTL of the zone (2 h, a setting of the zone)
// raises any lower max-age to 2 h, but it never touches no-cache or no-store.

export const PREFIX = '/mcp';
// A negative TTL means "do not cache"; it takes precedence over the cache rules of the zone since compatibility
// date 2025-04-02 (the Worker uses 2025-06-01, set in unytics/terraform)
export const NO_EDGE_CACHE = { cacheEverything: false, cacheTtlByStatus: { '100-599': -1 } };

export const API_PREFIX = '/api/';
export const COUNTS = '/api/counts';
// 60 s at the edge for a success, never for an error, whatever the Cache-Control of the server or the rules of the zone;
// errors are also sent with
// no-store by the server, so they are never kept
export const EDGE_CACHE_COUNTS = { cacheEverything: true, cacheTtlByStatus: { '200-299': 60, '300-599': -1 } };
export const COUNTS_BROWSER = 'no-cache';

export const isServer = (path) => path === PREFIX || path.startsWith(`${PREFIX}/`) || path.startsWith(API_PREFIX);
export const isCounts = (request, url) => (request.method === 'GET' || request.method === 'HEAD') && url.pathname === COUNTS;

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (!isServer(url.pathname)) {
      return fetch(request);  // the static site, untouched
    }
    if (!env.MCP_ORIGIN) {
      return new Response('The MCP server of Open Data Analytics is not configured yet', {
        status: 503, headers: { 'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'no-store' },
      });
    }
    const counts = isCounts(request, url);
    // The counts are the same for everyone: no query string, one entry in the cache
    const target = new URL(url.pathname + (counts ? '' : url.search), env.MCP_ORIGIN);
    // The client's address, for the rate limits of the server (Cloudflare sets CF-Connecting-IP on the request it
    // gives the Worker; the copy of the headers passes it on)
    const response = await fetch(new Request(target, request), { cf: counts ? EDGE_CACHE_COUNTS : NO_EDGE_CACHE });
    const answer = new Response(response.body, response);  // the body is a stream: nothing is read here
    answer.headers.set('Cache-Control', counts && response.ok ? COUNTS_BROWSER : 'no-store');
    answer.headers.delete('Expires');
    return answer;
  },
};
