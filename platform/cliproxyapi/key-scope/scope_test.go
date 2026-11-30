package main

import (
	"encoding/json"
	"net/http"
	"strings"
	"testing"
)

const (
	keyA = "sk-test-0123456789abcdefghijklmnopqrstuv"
	keyB = "sk-test-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
	// sdk/cliproxy/session.CallerScope(keyA) in CLIProxyAPI v8.1.8.
	scopeA  = "b7116df746bce7ab222ba6160d054293ed644d92360c4f0101f67bd85523b21c"
	botKey  = "sk-bot-not-restricted-0000000000000000000"
	claudeA = "claude-3f78f38c-a@example.com.json"
)

const config = `
enabled: true
priority: 0
keys:
  - name: friend
    key: ` + keyA + `
    models: [claude-sonnet-5-5, "gpt-5*"]
    auths: [` + claudeA + `, "codex-*"]
  - name: other
    key: ` + keyB + `
    models: ["*"]
    auths: ["*"]
labels:
  - {id: 0123456789abcdef, name: hermes}
`

func load(t *testing.T, configYAML string) error {
	t.Helper()
	raw, _ := json.Marshal(map[string]any{"config_yaml": []byte(configYAML), "schema_version": 11})
	_, err := handle("plugin.register", raw)
	return err
}

func mustLoad(t *testing.T) {
	t.Helper()
	if err := load(t, config); err != nil {
		t.Fatal(err)
	}
}

func callJSON[T any](t *testing.T, method string, request any) T {
	t.Helper()
	raw, _ := json.Marshal(request)
	out, ok := call(method, raw)
	if !ok {
		t.Fatalf("%s: %s", method, out)
	}
	var envelope struct {
		Result T `json:"result"`
	}
	if err := json.Unmarshal(out, &envelope); err != nil {
		t.Fatal(err)
	}
	return envelope.Result
}

func headers(pairs ...string) http.Header {
	h := http.Header{}
	for i := 0; i < len(pairs); i += 2 {
		h.Add(pairs[i], pairs[i+1])
	}
	return h
}

func TestCallerScopeMatchesCPA(t *testing.T) {
	if got := callerScope(keyA); got != scopeA {
		t.Fatalf("callerScope = %s", got)
	}
}

func TestRejectedConfigLeavesNoKeyWorking(t *testing.T) {
	for name, bad := range map[string]string{
		"typo":        "keys:\n  - key: " + keyA + "\n    model: [a]\n    auths: [b]\n",
		"no models":   "keys:\n  - key: " + keyA + "\n    auths: [b]\n",
		"no auths":    "keys:\n  - key: " + keyA + "\n    models: [a]\n",
		"short key":   "keys:\n  - key: sk-short\n    models: [a]\n    auths: [b]\n",
		"twice":       "keys:\n  - {key: " + keyA + ", models: [a], auths: [b]}\n  - {key: " + keyA + ", models: [a], auths: [b]}\n",
		"bad pattern": "keys:\n  - key: " + keyA + "\n    models: [\"[\"]\n    auths: [b]\n",
		"not yaml":    "keys: [",
	} {
		mustLoad(t)
		if err := load(t, bad); err == nil {
			t.Fatalf("%s: accepted", name)
		}
		got := callJSON[authResponse](t, "frontend_auth.authenticate", map[string]any{
			"Method": "POST", "Path": "/v1/chat/completions", "Headers": headers("Authorization", "Bearer "+keyA),
		})
		if got.Authenticated {
			t.Fatalf("%s: key still authenticates after a rejected config", name)
		}
	}
	if err := load(t, "enabled: true\n"); err != nil {
		t.Fatalf("no keys: %v", err)
	}
}

func TestAuthenticate(t *testing.T) {
	mustLoad(t)
	auth := func(method, route string, h http.Header) authResponse {
		return callJSON[authResponse](t, "frontend_auth.authenticate", map[string]any{"Method": method, "Path": route, "Headers": h})
	}
	for _, h := range []http.Header{
		headers("Authorization", "Bearer "+keyA),
		headers("Authorization", "bearer "+keyA),
		headers("X-Api-Key", keyA),
		headers("X-Goog-Api-Key", keyA),
	} {
		got := auth("POST", "/v1/messages", h)
		if !got.Authenticated || got.Principal != keyA {
			t.Fatalf("%v: %+v", h, got)
		}
	}
	if got := auth("POST", "/v1/chat/completions", headers("Authorization", "Bearer "+botKey)); got.Authenticated || got.DenyStatusCode != 0 {
		t.Fatalf("unknown key handled: %+v", got)
	}
	for _, allowed := range [][2]string{
		{"GET", "/v1/models"}, {"GET", "/v1/models/claude-sonnet-5-5"}, {"GET", "/v1beta/models"},
		{"POST", "/v1/chat/completions"}, {"POST", "/v1/completions"}, {"POST", "/v1/messages/count_tokens"},
		{"POST", "/v1/responses"}, {"POST", "/v1/responses/compact"},
		{"POST", "/v1beta/models/gemini-3-pro:generateContent"}, {"POST", "/v1beta/models/x:streamGenerateContent"},
		{"POST", "/v1beta/models/x:countTokens"},
	} {
		if got := auth(allowed[0], allowed[1], headers("X-Api-Key", keyA)); !got.Authenticated {
			t.Fatalf("%v refused: %+v", allowed, got)
		}
	}
	for _, refused := range [][2]string{
		{"GET", "/v1/responses"}, // the websocket
		{"POST", "/v1/images/generations"}, {"POST", "/v1/images/edits"}, {"POST", "/v1/videos"},
		{"POST", "/v1/audio/speech"}, {"POST", "/v1/tts"}, {"POST", "/v1/alpha/search"},
		{"POST", "/v1/live"}, {"GET", "/v1/realtime"}, {"POST", "/v1/realtime/client_secrets"},
		{"GET", "/v1/tunnel"}, {"POST", "/v1beta/interactions"}, {"GET", "/v1beta/models/gemini-3-pro"},
		{"POST", "/v1beta/models/x:embedContent"}, {"POST", "/backend-api/codex/responses"},
		{"GET", "/muse-code/models"}, {"POST", "/openai/v1/videos"}, {"DELETE", "/v1/models"},
	} {
		got := auth(refused[0], refused[1], headers("Authorization", "Bearer "+keyA))
		if got.Authenticated || got.DenyStatusCode != http.StatusForbidden {
			t.Fatalf("%v allowed: %+v", refused, got)
		}
	}
}

func TestInterceptModel(t *testing.T) {
	mustLoad(t)
	before := func(model string, h http.Header, scope string) interceptResponse {
		return callJSON[interceptResponse](t, "request.intercept_before", map[string]any{
			"RequestedModel": model, "Model": model, "Headers": h, "CallerScope": scope,
		})
	}
	a := headers("Authorization", "Bearer "+keyA)
	for _, ok := range []string{"claude-sonnet-5-5", "claude-sonnet-5-5(high)", "gpt-5.5", " gpt-5"} {
		if got := before(ok, a, scopeA); got.Terminate {
			t.Fatalf("%q refused", ok)
		}
	}
	for _, no := range []string{"claude-opus-5-5", "claude-opus-5-5(claude-sonnet-5-5)", "", "(high)", "auto", "muse-spark-1.3"} {
		got := before(no, a, scopeA)
		if !got.Terminate || got.StatusCode != http.StatusForbidden || got.TerminateScope != "" {
			t.Fatalf("%q allowed: %+v", no, got)
		}
	}
	// Found by its caller scope alone, by its key alone, or beside another credential.
	if got := before("claude-opus-5-5", nil, scopeA); !got.Terminate {
		t.Fatal("caller scope alone not enforced")
	}
	if got := before("claude-opus-5-5", a, ""); !got.Terminate {
		t.Fatal("header key alone not enforced")
	}
	if got := before("claude-opus-5-5", headers("Authorization", "Bearer "+botKey, "X-Api-Key", keyA), callerScope(botKey)); !got.Terminate {
		t.Fatal("restricted key beside a bot key not enforced")
	}
	// Two restricted keys: both must allow it.
	if got := before("gemini-3-pro", headers("Authorization", "Bearer "+keyB, "X-Api-Key", keyA), ""); !got.Terminate {
		t.Fatal("second restricted key ignored")
	}
	if got := before("claude-opus-5-5", headers("Authorization", "Bearer "+botKey), callerScope(botKey)); got.Terminate {
		t.Fatal("unrestricted key refused")
	}
}

func TestInterceptAccount(t *testing.T) {
	mustLoad(t)
	after := func(auth any) interceptResponse {
		meta := map[string]any{"caller_scope": scopeA}
		if auth != nil {
			meta["selected_auth_id"] = auth
		}
		return callJSON[interceptResponse](t, "request.intercept_after", map[string]any{
			"RequestedModel": "gpt-5.5", "Model": "gpt-5.5", "Metadata": meta,
		})
	}
	for _, ok := range []string{claudeA, "codex-1-b@example.com-team.json"} {
		if got := after(ok); got.Terminate {
			t.Fatalf("%s refused", ok)
		}
	}
	got := after("codex2-x.json")
	if !got.Terminate || got.TerminateScope != "credential" || strings.Contains(string(got.ResponseBody), "codex2") {
		t.Fatalf("other account: %+v %s", got, got.ResponseBody)
	}
	for _, unknown := range []any{nil, "", 42} {
		if got := after(unknown); !got.Terminate || got.TerminateScope != "" {
			t.Fatalf("auth %v: %+v", unknown, got)
		}
	}
}

func TestModelList(t *testing.T) {
	mustLoad(t)
	list := func(format, body string, h http.Header, scope string) string {
		got := callJSON[listResponse](t, "response.intercept_after", map[string]any{
			"Kind": "model_list", "SourceFormat": format, "RequestHeaders": h, "Body": []byte(body),
			"Metadata": map[string]any{"caller_scope": scope},
		})
		return string(got.Body)
	}
	openai := `{"object":"list","data":[{"id":"claude-sonnet-5-5"},{"id":"claude-opus-5-5"},{"id":"gpt-5.5"},{"slug":"muse-spark"}]}`
	if got := list("openai", openai, nil, scopeA); got != `{"data":[{"id":"claude-sonnet-5-5"},{"id":"gpt-5.5"}],"object":"list"}` {
		t.Fatalf("openai: %s", got)
	}
	claude := `{"data":[{"id":"claude-opus-5-5"},{"id":"claude-fable-5-dd-5.5-tpg"},{"id":"claude-sonnet-5-5"}],"first_id":"claude-opus-5-5","has_more":false,"last_id":"claude-sonnet-5-5"}`
	if got := list("claude", claude, headers("X-Api-Key", keyA), ""); got != `{"data":[{"id":"claude-fable-5-dd-5.5-tpg"},{"id":"claude-sonnet-5-5"}],"first_id":"claude-fable-5-dd-5.5-tpg","has_more":false,"last_id":"claude-sonnet-5-5"}` {
		t.Fatalf("claude: %s", got)
	}
	gemini := `{"models":[{"name":"models/gemini-3-pro"},{"name":"models/gpt-5.5"}]}`
	if got := list("gemini", gemini, headers("X-Goog-Api-Key", keyA), ""); got != `{"models":[{"name":"models/gpt-5.5"}]}` {
		t.Fatalf("gemini: %s", got)
	}
	if got := list("openai", "not json", nil, scopeA); got != `{"data":[]}` {
		t.Fatalf("broken list: %s", got)
	}
	if got := list("openai", openai, headers("Authorization", "Bearer "+botKey), callerScope(botKey)); got != "" {
		t.Fatalf("unrestricted list changed: %s", got)
	}
	got := callJSON[listResponse](t, "response.intercept_after", map[string]any{"Kind": "execution", "Body": []byte(openai), "Metadata": map[string]any{"caller_scope": scopeA}})
	if got.Body != nil {
		t.Fatal("execution response changed")
	}
}

func TestUnknownMethod(t *testing.T) {
	out, ok := call("plugin.quiesce", nil)
	if ok || !strings.Contains(string(out), "unknown_method") {
		t.Fatalf("%s", out)
	}
}
