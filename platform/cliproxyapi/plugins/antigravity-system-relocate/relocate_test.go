package main

import (
	"testing"

	"github.com/MoeForge/moego/json"
	"github.com/MoeForge/moego/ojson"
	"github.com/router-for-me/CLIProxyAPI/v8/sdk/pluginabi"
	"github.com/router-for-me/CLIProxyAPI/v8/sdk/pluginapi"
)

func texts(t *testing.T, body []byte, path string) []string {
	t.Helper()
	var out []string
	for _, part := range ojson.GetBytes(body, path).Array() {
		out = append(out, part.Get("text").String())
	}
	return out
}

func equal(a, b []string) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

func TestRelocateIntoFirstUserTurn(t *testing.T) {
	body := []byte(`{"project":"p","request":{"contents":[{"role":"user","parts":[{"text":"hi"}]},{"role":"model","parts":[{"text":"yo","thoughtSignature":"sig"}]}],` +
		`"systemInstruction":{"role":"user","parts":[{"text":"You are Claude Code, Anthropic's official CLI for Claude."},{"text":"rules"}]},` +
		`"tools":[{"functionDeclarations":[{"name":"read","description":"You are Claude Code"}]}]},"model":"gemini-4-neon-xhigh"}`)
	out := relocate(body)
	if out == nil {
		t.Fatal("relocate left a client system instruction in place")
	}
	if got := texts(t, out, "request.systemInstruction.parts"); !equal(got, []string{antigravitySystem}) {
		t.Fatalf("systemInstruction = %q", got)
	}
	if got := ojson.GetBytes(out, "request.systemInstruction.role").String(); got != "user" {
		t.Fatalf("systemInstruction.role = %q, want kept", got)
	}
	want := []string{"You are Claude Code, Anthropic's official CLI for Claude.", "rules", "hi"}
	if got := texts(t, out, "request.contents.0.parts"); !equal(got, want) {
		t.Fatalf("first user turn = %q, want %q", got, want)
	}
	if got := ojson.GetBytes(out, "request.contents.1").Raw; got != `{"role":"model","parts":[{"text":"yo","thoughtSignature":"sig"}]}` {
		t.Fatalf("later turns changed: %s", got)
	}
	if got := ojson.GetBytes(out, "request.tools").Raw; got != `[{"functionDeclarations":[{"name":"read","description":"You are Claude Code"}]}]` {
		t.Fatalf("tools changed: %s", got)
	}
	var keys []string
	ojson.GetBytes(out, "request").ForEach(func(key, _ ojson.Result) bool { keys = append(keys, key.String()); return true })
	if !equal(keys, []string{"contents", "systemInstruction", "tools"}) {
		t.Fatalf("request key order = %q", keys)
	}
	if relocate(out) != nil {
		t.Fatal("a second pass moved Antigravity's own identity")
	}
}

func TestRelocateBeforeLeadingModelTurn(t *testing.T) {
	body := []byte(`{"request":{"system_instruction":{"parts":[{"text":"sys"}]},"contents":[{"role":"model","parts":[{"text":"hello"}]},{"role":"user","parts":[{"text":"q"}]}]}}`)
	out := relocate(body)
	turns := ojson.GetBytes(out, "request.contents").Array()
	if len(turns) != 3 || turns[0].Get("role").String() != "user" || turns[0].Get("parts.0.text").String() != "sys" ||
		turns[1].Get("role").String() != "model" || turns[2].Get("parts.0.text").String() != "q" {
		t.Fatalf("contents = %s", ojson.GetBytes(out, "request.contents").Raw)
	}
	if got := texts(t, out, "request.system_instruction.parts"); !equal(got, []string{antigravitySystem}) {
		t.Fatalf("system_instruction = %q", got)
	}
}

func TestRelocateLeavesBodiesAsTheyAre(t *testing.T) {
	for name, body := range map[string]string{
		"no system":       `{"request":{"contents":[{"role":"user","parts":[{"text":"hi"}]}]}}`,
		"blank system":    `{"request":{"systemInstruction":{"parts":[{"text":"  "}]},"contents":[{"role":"user","parts":[{"text":"hi"}]}]}}`,
		"no contents":     `{"request":{"systemInstruction":{"parts":[{"text":"sys"}]}}}`,
		"already handled": `{"request":{"systemInstruction":{"parts":[{"text":` + string(must(json.Marshal(antigravitySystem))) + `}]},"contents":[]}}`,
		"hermes persona": `{"request":{"systemInstruction":{"role":"user","parts":[{"text":"You are Mahoraga, a coding bot.\n\nFor help with Hermes Agent itself — configuring, setting up, using, extending, or troubleshooting it — see the docs."}]},` +
			`"contents":[{"role":"user","parts":[{"text":"hi"}]}]}}`,
	} {
		if relocate([]byte(body)) != nil {
			t.Errorf("%s: body changed", name)
		}
	}
}

func TestAppliesOnlyToAntigravityGemini(t *testing.T) {
	cases := []struct {
		to, model string
		want      bool
	}{
		{"antigravity", "gemini-4-neon-xhigh", true},
		{"Antigravity", "Gemini-3.8-flash-high", true},
		{"antigravity", "claude-sonnet-5-5", false},
		{"antigravity", "gpt-oss-120b-medium", false},
		{"gemini", "gemini-3.8-flash-high", false},
		{"codex", "gpt-6.2-sol", false},
	}
	for _, c := range cases {
		if got := applies(c.to, c.model); got != c.want {
			t.Errorf("applies(%q, %q) = %v", c.to, c.model, got)
		}
	}
}

// The host keeps its own body when the response body is empty (callRequestNormalizer).
func TestNormalizeMethodOverHostJSON(t *testing.T) {
	body := []byte(`{"request":{"systemInstruction":{"parts":[{"text":"sys"}]},"contents":[{"role":"user","parts":[{"text":"hi"}]}]}}`)
	call := func(to, model string) pluginapi.PayloadResponse {
		raw := must(json.Marshal(pluginapi.RequestTransformRequest{FromFormat: "claude", ToFormat: to, Model: model, Body: body}))
		resp, err := handleMethod(pluginabi.MethodRequestNormalize, raw)
		if err != nil {
			t.Fatal(err)
		}
		var env struct {
			OK     bool
			Result pluginapi.PayloadResponse
		}
		if err = json.Unmarshal(resp, &env); err != nil || !env.OK {
			t.Fatalf("envelope %s: %v", resp, err)
		}
		return env.Result
	}
	if got := call("antigravity", "gemini-4-carbon-high"); len(got.Body) == 0 || ojson.GetBytes(got.Body, "request.contents.0.parts.0.text").String() != "sys" {
		t.Fatalf("relocated body = %s", got.Body)
	}
	if got := call("antigravity", "claude-opus-5-5"); len(got.Body) != 0 {
		t.Fatalf("Claude on Antigravity changed: %s", got.Body)
	}
}

func must[T any](v T, err error) T {
	if err != nil {
		panic(err)
	}
	return v
}
