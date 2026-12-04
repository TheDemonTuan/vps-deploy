// edge_lb.py's smoke checks send X-Edge-Smoke and read X-Edge-Version back: proof that the version
// they named (Cloudflare-Workers-Version-Overrides) is the one that answered. Other requests are
// left as they are; a WebSocket upgrade (101) cannot be copied.
export function stamp(request, env, response) {
  if (!request.headers.has("x-edge-smoke") || !env.VERSION || response.status === 101) return response;
  const stamped = new Response(response.body, response);
  stamped.headers.set("x-edge-version", env.VERSION.id);
  return stamped;
}
