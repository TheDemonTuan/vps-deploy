package main

import (
	"strings"

	"github.com/MoeForge/moego/json"
	"github.com/MoeForge/moego/ojson"
)

// antigravitySystem is the identity the Antigravity client itself sends as systemInstruction
// (OmniRoute's ANTIGRAVITY_DEFAULT_SYSTEM).
const antigravitySystem = "You are Antigravity, a powerful agentic AI coding assistant designed by the Google Deepmind team working on Advanced Agentic Coding.\n" +
	"You are pair programming with a USER to solve their coding task. The task may require creating a new codebase, modifying or debugging an existing codebase, or simply answering a question.\n" +
	"**Absolute paths only**\n" +
	"**Proactiveness**"

var antigravitySystemParts = func() []byte {
	text, _ := json.Marshal(antigravitySystem)
	return []byte(`[{"text":` + string(text) + `}]`)
}()

// hermesMarker opens the help paragraph every Hermes Agent system prompt carries, with its own
// persona too. Hermes keeps its system prompt where it is, made acceptable by Home's
// sensitive-patterns-replace rules (they rewrite systemInstruction only).
const hermesMarker = "For help with Hermes Agent itself"

// applies limits the plugin to Gemini models served by the Antigravity provider; every other
// provider and model passes through untouched.
func applies(toFormat, model string) bool {
	return strings.EqualFold(toFormat, "antigravity") && strings.HasPrefix(strings.ToLower(model), "gemini-")
}

// relocate moves the client's system instruction to the start of the first user turn and leaves
// Antigravity's own identity in systemInstruction: Google answers other agents' system prompts
// (Claude Code, omp, ...) with a bare 429 RESOURCE_EXHAUSTED, user turns it lets through
// (OmniRoute PR #9701, CLIProxyAPI #7608). Returns nil when the body stays as it is.
func relocate(body []byte) []byte {
	prefix := ""
	if ojson.GetBytesNoCopy(body, "request").IsObject() {
		prefix = "request."
	}
	systemKey := prefix + "systemInstruction"
	system := ojson.GetBytes(body, systemKey)
	if !system.Exists() {
		systemKey = prefix + "system_instruction"
		system = ojson.GetBytes(body, systemKey)
	}
	contents := ojson.GetBytes(body, prefix+"contents")
	parts := system.Get("parts")
	if !parts.IsArray() || !contents.IsArray() {
		return nil
	}
	moved := parts.Array()
	if !hasText(moved) || mentions(moved, hermesMarker) || (len(moved) == 1 && moved[0].Get("text").String() == antigravitySystem) {
		return nil
	}

	turns := contents.Array()
	var path, value string
	if len(turns) > 0 && turns[0].Get("role").String() == "user" && turns[0].Get("parts").IsArray() {
		path, value = prefix+"contents.0.parts", joinRaw(moved, turns[0].Get("parts").Array())
	} else {
		// A history that opens with a model turn gets its own user turn: the text there would read as the model's.
		userTurn := ojson.Result{Raw: `{"role":"user","parts":` + joinRaw(moved, nil) + `}`}
		path, value = prefix+"contents", joinRaw([]ojson.Result{userTurn}, turns)
	}
	out, err := ojson.SetRawBytes(body, path, []byte(value))
	if err != nil {
		return nil
	}
	if out, err = ojson.SetRawBytes(out, systemKey+".parts", antigravitySystemParts); err != nil {
		return nil
	}
	return out
}

func hasText(parts []ojson.Result) bool {
	for _, part := range parts {
		if strings.TrimSpace(part.Get("text").String()) != "" {
			return true
		}
	}
	return false
}

func mentions(parts []ojson.Result, s string) bool {
	for _, part := range parts {
		if strings.Contains(part.Get("text").String(), s) {
			return true
		}
	}
	return false
}

// joinRaw renders the elements of first then rest as one JSON array, each element's bytes unchanged.
func joinRaw(first, rest []ojson.Result) string {
	var b strings.Builder
	b.WriteByte('[')
	for i, item := range append(append([]ojson.Result(nil), first...), rest...) {
		if i > 0 {
			b.WriteByte(',')
		}
		b.WriteString(item.Raw)
	}
	b.WriteByte(']')
	return b.String()
}
