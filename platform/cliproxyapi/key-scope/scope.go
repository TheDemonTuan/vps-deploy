package main

import (
	"bytes"
	_ "embed"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"path"
	"strings"
	"sync/atomic"

	"gopkg.in/yaml.v3"
)

const (
	pluginID      = "tdt-key-scope"
	pluginVersion = "0.1.0"
	// Schema 7: the first that omits bodies on request and auth calls and honours a refusal
	// scoped to one account; 11 is CPA v8.1.8's.
	minSchema uint32 = 7
	maxSchema uint32 = 11
	// CPA's built-in keys are sk- plus 48 characters; a short key could be guessed.
	minKeyLength = 32
)

var errUnknownMethod = errors.New("unknown method")

// keysPage is the panel's "Key scope" page (/v0/resource/plugins/tdt-key-scope/keys): it lists
// access.api-keys and keys[] and moves a key between them, in one write through CPA's own
// management API with the panel's key, so it serves nothing secret.
//
//go:embed keys.html
var keysPage []byte

// keyPolicy is one restricted client key (plugins.configs.tdt-key-scope.keys[]). It works only
// through this plugin, so it never belongs in access.api-keys: if the plugin is off, broken or
// misconfigured, the key stops working instead of becoming unrestricted.
type keyPolicy struct {
	Name   string   `yaml:"name"`
	Key    string   `yaml:"key"`
	Models []string `yaml:"models"`
	Auths  []string `yaml:"auths"`
}

type policySet struct {
	byKey   map[string]*keyPolicy
	byScope map[string]*keyPolicy
}

// nil until a configuration is accepted, and after one is rejected: no restricted key works.
var policies atomic.Pointer[policySet]

func handle(method string, raw []byte) (any, error) {
	switch method {
	case "plugin.register", "plugin.reconfigure":
		return register(raw)
	case "frontend_auth.identifier":
		return map[string]string{"identifier": pluginID}, nil
	case "frontend_auth.authenticate":
		return authenticate(raw), nil
	case "request.intercept_before":
		return intercept(raw, false), nil
	case "request.intercept_after":
		return intercept(raw, true), nil
	case "response.intercept_after":
		return filterModelList(raw), nil
	case "management.register":
		return map[string]any{"resources": []map[string]string{{
			"Path":        "/keys",
			"Menu":        "Key scope",
			"Description": "Client keys: limit any key to the models and accounts it may use.",
		}}}, nil
	case "management.handle":
		return map[string]any{
			"StatusCode": http.StatusOK,
			"Headers":    http.Header{"Content-Type": {"text/html; charset=utf-8"}, "Cache-Control": {"no-store"}},
			"Body":       keysPage,
		}, nil
	}
	return nil, errUnknownMethod
}

func register(raw []byte) (any, error) {
	policies.Store(nil)
	var req struct {
		ConfigYAML    []byte `json:"config_yaml"`
		SchemaVersion uint32 `json:"schema_version"`
	}
	if err := json.Unmarshal(raw, &req); err != nil {
		return nil, fmt.Errorf("lifecycle request: %w", err)
	}
	if req.SchemaVersion < minSchema {
		return nil, fmt.Errorf("CLIProxyAPI plugin schema %d is older than %d", req.SchemaVersion, minSchema)
	}
	set, err := parsePolicies(req.ConfigYAML)
	if err != nil {
		return nil, err
	}
	policies.Store(set)
	return map[string]any{
		"schema_version": min(req.SchemaVersion, maxSchema),
		"metadata": map[string]any{
			"Name":             "TDT key scope",
			"Version":          pluginVersion,
			"Author":           "TheDemonTuan",
			"GitHubRepository": "https://github.com/TheDemonTuan/vps-deploy",
			"Logo":             "",
			// None: the Key scope page (keysPage) edits keys[].
			"ConfigFields": []any{},
		},
		"capabilities": map[string]bool{
			"management_api":                       true,
			"frontend_auth_provider":               true,
			"frontend_auth_omit_body":              true,
			"request_interceptor":                  true,
			"request_interceptor_omit_body_before": true,
			"request_interceptor_omit_body_after":  true,
			"response_interceptor":                 true,
		},
	}, nil
}

// parsePolicies reads keys[] strictly: a misspelt field or an empty list rejects the whole
// configuration rather than loosening a key. labels[] (the page's names for unrestricted keys)
// and every other field are not read.
func parsePolicies(configYAML []byte) (*policySet, error) {
	var top struct {
		Keys yaml.Node `yaml:"keys"`
	}
	if err := yaml.Unmarshal(configYAML, &top); err != nil {
		return nil, fmt.Errorf("config: %w", err)
	}
	var keys []keyPolicy
	if !top.Keys.IsZero() {
		raw, err := yaml.Marshal(&top.Keys)
		if err != nil {
			return nil, fmt.Errorf("keys: %w", err)
		}
		decoder := yaml.NewDecoder(bytes.NewReader(raw))
		decoder.KnownFields(true)
		if err := decoder.Decode(&keys); err != nil {
			return nil, fmt.Errorf("keys: %w", err)
		}
	}
	set := &policySet{byKey: make(map[string]*keyPolicy, len(keys)), byScope: make(map[string]*keyPolicy, len(keys))}
	for i := range keys {
		policy := &keys[i]
		label := policy.Name
		if label == "" {
			label = fmt.Sprintf("keys[%d]", i)
		}
		if len(policy.Key) < minKeyLength || strings.ContainsAny(policy.Key, " \t\r\n") {
			return nil, fmt.Errorf("%s: key needs at least %d characters and no spaces", label, minKeyLength)
		}
		if _, listed := set.byKey[policy.Key]; listed {
			return nil, fmt.Errorf("%s: key listed twice", label)
		}
		if err := checkPatterns(policy.Models); err != nil {
			return nil, fmt.Errorf("%s: models: %w", label, err)
		}
		if err := checkPatterns(policy.Auths); err != nil {
			return nil, fmt.Errorf("%s: auths: %w", label, err)
		}
		set.byKey[policy.Key] = policy
		set.byScope[callerScope(policy.Key)] = policy
	}
	return set, nil
}

func checkPatterns(patterns []string) error {
	if len(patterns) == 0 {
		return errors.New("empty: list what this key may use")
	}
	for _, pattern := range patterns {
		if pattern == "" || strings.TrimSpace(pattern) != pattern {
			return fmt.Errorf("%q: empty or padded", pattern)
		}
		if _, err := path.Match(pattern, ""); err != nil {
			return fmt.Errorf("%q: %w", pattern, err)
		}
	}
	return nil
}

// callerScope is CPA's sdk/cliproxy/session.CallerScope (v8.1.8): the scope of a request whose
// principal is key. Requests are matched by the key in their headers too, so a change to it
// upstream cannot loosen a key.
func callerScope(key string) string {
	sum := sha256.Sum256([]byte("cli-proxy-api:caller-scope:v1\x00" + key))
	return hex.EncodeToString(sum[:])
}

// restricted returns the policy of every restricted key the request carries, in the headers
// CPA's own key check reads, or that its caller scope belongs to. Each of them must allow it.
func restricted(set *policySet, headers http.Header, scope string) []*keyPolicy {
	var found []*keyPolicy
	add := func(policy *keyPolicy) {
		for _, seen := range found {
			if seen == policy {
				return
			}
		}
		if policy != nil {
			found = append(found, policy)
		}
	}
	for _, value := range headers.Values("Authorization") {
		add(set.byKey[bearer(value)])
	}
	for _, name := range []string{"X-Api-Key", "X-Goog-Api-Key"} {
		for _, value := range headers.Values(name) {
			add(set.byKey[value])
		}
	}
	add(set.byScope[strings.TrimSpace(scope)])
	return found
}

// bearer reads an Authorization value the way CPA's built-in key check does.
func bearer(value string) string {
	scheme, token, found := strings.Cut(value, " ")
	if !found || !strings.EqualFold(scheme, "bearer") {
		return value
	}
	return strings.TrimSpace(token)
}

func matches(patterns []string, value string) bool {
	for _, pattern := range patterns {
		if pattern == "*" {
			return true
		}
		if ok, _ := path.Match(pattern, value); ok {
			return true
		}
	}
	return false
}

// modelPath reports the routes a restricted key may call: the model lists and the model
// requests that pass CPA's request interceptors. Images, video, audio, realtime and live
// sessions, the Responses websocket, Gemini interactions and model details, Codex search and
// every route outside /v1 and /v1beta are refused.
func modelPath(method, route string) bool {
	switch method + " " + route {
	case "GET /v1/models", "GET /v1beta/models",
		"POST /v1/chat/completions", "POST /v1/completions",
		"POST /v1/messages", "POST /v1/messages/count_tokens",
		"POST /v1/responses", "POST /v1/responses/compact":
		return true
	}
	switch {
	case method == http.MethodGet && strings.HasPrefix(route, "/v1/models/"):
		// Picked from the list this plugin has already filtered.
		return true
	case method == http.MethodPost && strings.HasPrefix(route, "/v1beta/models/"):
		for _, action := range []string{":generateContent", ":streamGenerateContent", ":countTokens"} {
			if strings.HasSuffix(route, action) {
				return true
			}
		}
	}
	return false
}

type authResponse struct {
	Authenticated  bool
	Principal      string            `json:",omitempty"`
	Metadata       map[string]string `json:",omitempty"`
	DenyStatusCode int               `json:",omitempty"`
	DenyMessage    string            `json:",omitempty"`
}

// authenticate accepts a restricted key (CPA's own keys are checked before this) on the model
// routes only. The principal is the key itself, as for CPA's own keys, so its caller scope is
// what callerScope computes.
func authenticate(raw []byte) authResponse {
	set := policies.Load()
	var req struct {
		Method  string
		Path    string
		Headers http.Header
	}
	if set == nil || json.Unmarshal(raw, &req) != nil {
		return authResponse{}
	}
	found := restricted(set, req.Headers, "")
	if len(found) == 0 {
		return authResponse{}
	}
	if !modelPath(req.Method, req.Path) {
		return authResponse{DenyStatusCode: http.StatusForbidden, DenyMessage: "this key may only list models and send model requests"}
	}
	return authResponse{Authenticated: true, Principal: found[0].Key, Metadata: map[string]string{"key_name": found[0].Name}}
}

type interceptResponse struct {
	Terminate       bool        `json:",omitempty"`
	TerminateScope  string      `json:",omitempty"`
	StatusCode      int         `json:",omitempty"`
	ResponseHeaders http.Header `json:",omitempty"`
	ResponseBody    []byte      `json:",omitempty"`
}

// refuse ends the request, or with scope "credential" only this account's attempt: CPA then
// tries its next account and answers with this when none is left.
func refuse(status int, message, scope string) interceptResponse {
	body, _ := json.Marshal(map[string]any{"error": map[string]string{"message": message, "type": "permission_error", "code": "key_scope"}})
	return interceptResponse{
		Terminate:       true,
		TerminateScope:  scope,
		StatusCode:      status,
		ResponseHeaders: http.Header{"Content-Type": {"application/json"}},
		ResponseBody:    body,
	}
}

// intercept checks the model before CPA picks an account, then each account it picks.
func intercept(raw []byte, afterAuth bool) interceptResponse {
	var req struct {
		Model          string
		RequestedModel string
		Headers        http.Header
		CallerScope    string
		Metadata       map[string]any
	}
	if err := json.Unmarshal(raw, &req); err != nil {
		return refuse(http.StatusInternalServerError, "key scope check failed", "")
	}
	set := policies.Load()
	if set == nil {
		return interceptResponse{}
	}
	scope := req.CallerScope
	if scope == "" {
		scope, _ = req.Metadata["caller_scope"].(string)
	}
	found := restricted(set, req.Headers, scope)
	if len(found) == 0 {
		return interceptResponse{}
	}
	model := req.RequestedModel
	if model == "" {
		model = req.Model
	}
	model = baseModel(strings.TrimSpace(model))
	if model == "" {
		return refuse(http.StatusForbidden, "a request with this key must name a model", "")
	}
	for _, policy := range found {
		if !matches(policy.Models, model) {
			return refuse(http.StatusForbidden, fmt.Sprintf("model %q is not allowed for this key", model), "")
		}
	}
	if !afterAuth {
		return interceptResponse{}
	}
	authID, _ := req.Metadata["selected_auth_id"].(string)
	if authID == "" {
		return refuse(http.StatusForbidden, "the account for this request is unknown", "")
	}
	for _, policy := range found {
		if !matches(policy.Auths, authID) {
			// No account name in the message: those are the owner's sign-ins.
			return refuse(http.StatusForbidden, fmt.Sprintf("no account this key may use serves %q", model), "credential")
		}
	}
	return interceptResponse{}
}

// baseModel drops a thinking suffix, model(level), as CPA's thinking.ParseSuffix does.
func baseModel(model string) string {
	if open := strings.LastIndex(model, "("); open >= 0 && strings.HasSuffix(model, ")") {
		return model[:open]
	}
	return model
}

type listResponse struct {
	Headers http.Header `json:",omitempty"`
	Body    []byte      `json:",omitempty"`
}

// filterModelList trims /v1/models and /v1beta/models to what a restricted key may request.
func filterModelList(raw []byte) listResponse {
	// Every non-streamed response comes here too; the host sends Kind first.
	if bytes.HasPrefix(raw, []byte(`{"Kind":"`)) && !bytes.HasPrefix(raw, []byte(`{"Kind":"model_list"`)) {
		return listResponse{}
	}
	set := policies.Load()
	var req struct {
		Kind           string
		SourceFormat   string
		RequestHeaders http.Header
		Body           []byte
		Metadata       map[string]any
	}
	if set == nil || json.Unmarshal(raw, &req) != nil || req.Kind != "model_list" {
		return listResponse{}
	}
	scope, _ := req.Metadata["caller_scope"].(string)
	found := restricted(set, req.RequestHeaders, scope)
	if len(found) == 0 {
		return listResponse{}
	}
	return listResponse{
		Headers: http.Header{"Cache-Control": {"private, no-store"}},
		Body:    allowedModels(req.Body, req.SourceFormat, found),
	}
}

func allowedModels(body []byte, format string, found []*keyPolicy) []byte {
	var list map[string]json.RawMessage
	if json.Unmarshal(body, &list) != nil || list == nil {
		list = map[string]json.RawMessage{}
	}
	field := "data"
	if format == "gemini" {
		field = "models"
	}
	if _, ok := list[field]; !ok {
		list[field] = json.RawMessage("[]")
	}
	for _, field := range []string{"data", "models"} {
		value, ok := list[field]
		if !ok {
			continue
		}
		var items []json.RawMessage
		_ = json.Unmarshal(value, &items)
		kept := make([]json.RawMessage, 0, len(items))
		var first, last string
		for _, item := range items {
			shown, model := listedModel(item, format)
			if model == "" || !allowsAll(found, model) {
				continue
			}
			if first == "" {
				first = shown
			}
			last = shown
			kept = append(kept, item)
		}
		list[field], _ = json.Marshal(kept)
		if format == "claude" && field == "data" {
			list["first_id"], _ = json.Marshal(first)
			list["last_id"], _ = json.Marshal(last)
		}
	}
	out, _ := json.Marshal(list)
	return out
}

func allowsAll(found []*keyPolicy, model string) bool {
	for _, policy := range found {
		if !matches(policy.Models, model) {
			return false
		}
	}
	return true
}

// listedModel returns a list entry's id as shown and as a request names it: Gemini lists
// models/<id>, and CPA's Anthropic list shows a non-claude id as claude-fable-5-dd-<reversed>,
// which its Claude routes decode before the request interceptors run.
func listedModel(item json.RawMessage, format string) (shown, model string) {
	var entry struct {
		ID   string `json:"id"`
		Slug string `json:"slug"`
		Name string `json:"name"`
	}
	if json.Unmarshal(item, &entry) != nil {
		return "", ""
	}
	if format == "gemini" {
		return entry.Name, strings.TrimPrefix(entry.Name, "models/")
	}
	shown = entry.ID
	if shown == "" {
		shown = entry.Slug
	}
	model = shown
	if encoded, ok := strings.CutPrefix(shown, "claude-fable-5-dd-"); ok && format == "claude" && encoded != "" {
		runes := []rune(encoded)
		for i, j := 0, len(runes)-1; i < j; i, j = i+1, j-1 {
			runes[i], runes[j] = runes[j], runes[i]
		}
		model = string(runes)
	}
	return shown, model
}
