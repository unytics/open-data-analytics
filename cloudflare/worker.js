// Deployed by Terraform, in unytics/terraform (cloudflare/opendata.tf: Worker opendata-mcp-router, routes
// opendata.unytics.io/mcp* and opendata.unytics.io/api/*, bindings MCP_ORIGIN and ORIGIN_AUTH (a secret), compatibility date 2025-06-01), from this file at the commit pinned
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
// Cloudflare keeps nothing the server answers, /api/counts included: a reader who reloads the page right after a vote
// must see it. A fetch() from a Worker reads through the cache of the zone, under the URL of the service (*.run.app),
// and the zone has a "cache everything" rule: every forwarded request is sent with cache: 'no-store' (NO_EDGE_CACHE),
// which skips the lookup in that cache (an older copy, kept by an earlier version of this Worker, is never served)
// and never stores the answer, whatever the cache rules of the zone. Every answer is sent to browsers with
// Cache-Control: no-store (the Browser Cache TTL of the zone, 2 h, never touches no-store). The server keeps no
// cache either: it reads the counts from its database at each request (mcp/oda_mcp/api.py).
//
// Only the Worker may call the server: the service also answers at its own address (*.run.app), where a client could
// write CF-Connecting-IP itself. Every forwarded request carries the secret ORIGIN_AUTH (given by Terraform, the same
// value as the secret of the server) in the header X-Origin-Auth; the server refuses any request without it
// (mcp/oda_mcp/origin.py). A value of that header sent by the client is never passed on.

export const PREFIX = '/mcp';
// The standard cache option of fetch() (compatibility date 2024-11-11 or later; the Worker uses 2025-06-01, set in
// unytics/terraform): no lookup in the cache of the zone, no store
export const NO_EDGE_CACHE = { cache: 'no-store' };
export const BROWSER = 'no-store';

export const API_PREFIX = '/api/';

export const ORIGIN_AUTH_HEADER = 'X-Origin-Auth';

export const isServer = (path) => path === PREFIX || path.startsWith(`${PREFIX}/`) || path.startsWith(API_PREFIX);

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
    const target = new URL(url.pathname + url.search, env.MCP_ORIGIN);
    // The client's address, for the rate limits of the server (Cloudflare sets CF-Connecting-IP on the request it
    // gives the Worker; the copy of the headers passes it on)
    const forwarded = new Request(target, request);
    forwarded.headers.delete(ORIGIN_AUTH_HEADER);
    if (env.ORIGIN_AUTH) {
      forwarded.headers.set(ORIGIN_AUTH_HEADER, env.ORIGIN_AUTH);
    }
    const response = await fetch(forwarded, NO_EDGE_CACHE);
    const answer = new Response(response.body, response);  // the body is a stream: nothing is read here
    answer.headers.set('Cache-Control', BROWSER);
    answer.headers.delete('Expires');
    return answer;
  },
};
