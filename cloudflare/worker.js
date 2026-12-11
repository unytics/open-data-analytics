// Deployed by Terraform, in unytics/terraform (cloudflare/opendata.tf: Worker opendata-mcp-router, route
// opendata.unytics.io/mcp*, binding MCP_ORIGIN, compatibility date 2025-06-01), from this file at the commit pinned
// there: a change here is published only when that pinned commit is changed in unytics/terraform. No workflow of
// this repository deploys it, and this repository holds no Cloudflare token.
//
// Cloudflare Worker in front of opendata.unytics.io (route opendata.unytics.io/mcp*):
// - /mcp and every path under it (/mcp/, /mcp/health...) are forwarded to the MCP server on Cloud Run (MCP_ORIGIN,
//   its *.run.app URL, given by Terraform). The path is kept as is: the server is served under /mcp
//   (PUBLIC_URL=https://opendata.unytics.io/mcp). Method, headers, body and query string are passed on; the answer
//   is streamed back as it comes (Server-Sent Events included), never buffered.
// - any other path the route covers (/mcpfoo, /mcp-something) is not the server: it goes on to the static site
//   (GitHub Pages) untouched. Paths outside the route never reach the Worker.
//
// Cloudflare never keeps what the server answers: a fetch() from a Worker reads through the cache of the zone, under
// the URL of the service (*.run.app), with the zone's cache rules. Every forwarded request bypasses that cache
// (NO_EDGE_CACHE) and every answer is sent with Cache-Control: no-store.

export const PREFIX = '/mcp';
// A negative TTL means "do not cache"; it takes precedence over the cache rules of the zone since compatibility
// date 2025-04-02 (the Worker uses 2025-06-01, set in unytics/terraform)
export const NO_EDGE_CACHE = { cacheEverything: false, cacheTtlByStatus: { '100-599': -1 } };

export const isServer = (path) => path === PREFIX || path.startsWith(`${PREFIX}/`);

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
    const response = await fetch(new Request(target, request), { cf: NO_EDGE_CACHE });
    const answer = new Response(response.body, response);  // the body is a stream: nothing is read here
    answer.headers.set('Cache-Control', 'no-store');
    answer.headers.delete('Expires');
    return answer;
  },
};
