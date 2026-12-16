# One OpenAI route of mag-llm.conf to mag-audit-gateway. Preflight is answered
# here; a foreign origin gets no CORS header, so its page cannot read anything.
if ($request_method = OPTIONS) {
    add_header Vary Origin always;
    add_header Access-Control-Allow-Origin $mag_llm_origin always;
    add_header Access-Control-Allow-Methods "GET, POST, OPTIONS" always;
    add_header Access-Control-Allow-Headers "authorization, content-type" always;
    add_header Access-Control-Allow-Private-Network true always;
    add_header Access-Control-Max-Age 600 always;
    return 204;
}
if ($mag_llm_owner = 0) { return 403; }
proxy_pass http://127.0.0.1:8080;
proxy_http_version 1.1;
proxy_set_header Host 127.0.0.1:8080;
proxy_set_header Connection "";
# The gateway picks a server by X-Mag-*; a browser names the model in the body.
proxy_set_header X-Mag-Slot "";
proxy_set_header X-Mag-Model "";
proxy_set_header X-Mag-Bot "promptgraph";
proxy_set_header X-Mag-Session "";
proxy_set_header Authorization "";
proxy_set_header Cookie "";
proxy_set_header Origin "";
proxy_set_header Tailscale-User-Login "";
proxy_set_header Tailscale-User-Name "";
proxy_set_header Tailscale-User-Profile-Pic "";
# Streamed answers come token by token; a CPU prefill can take minutes.
proxy_buffering off;
proxy_cache off;
proxy_read_timeout 3700s;
proxy_send_timeout 3700s;
