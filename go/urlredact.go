package otelhelper

import (
	"context"
	"net/url"
	"strings"

	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/codes"
	"go.opentelemetry.io/otel/trace"
	"go.opentelemetry.io/otel/trace/embedded"
)

// redactedQueryParams are the query parameters whose values the helper
// replaces with "REDACTED" in url.full (contract design D1 "URL query
// redaction", task A28): request signatures and the credentials and session
// tokens that travel with them — AWS SigV4 (X-Amz-Signature, X-Amz-Credential,
// X-Amz-Security-Token) and SigV2 (AWSAccessKeyId, Signature), Google Cloud
// Storage (X-Goog-Signature) and Azure SAS (sig). The same list in Python and
// Node.js (instrumentation-http's default), a superset of the semconv
// default (AWSAccessKeyId, Signature, sig, X-Goog-Signature); names match
// exactly (case-sensitive) after percent-decoding, so a lower-case name is
// kept, and ";" is not a separator. Since A30 (2026-11-05) also the OAuth 2.0
// bearer token in a query (access_token, RFC 6750 section 2.3) and the
// Google Cloud Storage signed-URL credential (X-Goog-Credential, V4;
// GoogleAccessId, V2), in every language.
var redactedQueryParams = []string{
	"sig", "Signature", "AWSAccessKeyId", "X-Goog-Signature",
	"X-Amz-Signature", "X-Amz-Credential", "X-Amz-Security-Token",
	"access_token", "X-Goog-Credential", "GoogleAccessId",
}

const (
	urlFullKey  attribute.Key = "url.full"
	urlQueryKey attribute.Key = "url.query"
)

// RedactedQueryParams returns a copy of the query parameter names whose
// values NewHTTPTransport writes as REDACTED in url.full (A28).
func RedactedQueryParams() []string { return append([]string(nil), redactedQueryParams...) }

func isRedactedParam(name string) bool {
	for _, p := range redactedQueryParams {
		if p == name {
			return true
		}
	}
	return false
}

// maxQuery bounds the query of a url.query or url.full attribute, in bytes
// (contract design D1, amendment 2026-12-09, task A69; the same in every
// language). Redaction makes a short value longer ("&" becomes "REDACTED&"), and
// the query can come from a client: without a bound one request of net/http's
// default 1 MB of headers gives a 9 MB attribute, which a receiver refuses
// together with the whole batch.
const maxQuery = 2048

const redacted = "REDACTED"

// boundQuery is raw with each part between "&" replaced by rewrite(part), at
// most maxQuery bytes long: one last REDACTED stands for the parts that do not
// fit, which are not read. A result that fits is written whole, so the cut is
// never inside a parameter and a second pass changes nothing.
func boundQuery(raw string, rewrite func(part string) string) string {
	const closing = "&" + redacted
	var b strings.Builder
	cut := -1 // the length up to the last part that leaves room for closing
	for first, more := true, true; more; first = false {
		var part string
		part, raw, more = strings.Cut(raw, "&")
		part = rewrite(part)
		if !first {
			b.WriteByte('&')
		}
		if b.Len()+len(part) > maxQuery {
			if cut < 0 {
				return redacted
			}
			return b.String()[:cut] + closing
		}
		b.WriteString(part)
		if b.Len()+len(closing) <= maxQuery {
			cut = b.Len()
		}
	}
	return b.String()
}

// redactQuery replaces the value of each redactedQueryParams parameter in a
// raw query, keeping every other byte as written (no re-encoding, no
// reordering); a listed name without "=" has no value and is kept as is. The
// result is bounded (boundQuery).
func redactQuery(raw string) string {
	return boundQuery(raw, func(part string) string {
		key, _, hasValue := strings.Cut(part, "=")
		if !hasValue {
			return part
		}
		name, err := url.QueryUnescape(key)
		if err != nil {
			name = key
		}
		if isRedactedParam(name) {
			return key + "=" + redacted
		}
		return part
	})
}

// redactURLQuery is u with the redactedQueryParams values redacted in its
// query, which is bounded, and its fragment bounded (boundFragment).
func redactURLQuery(u string) string {
	before, query, ok := strings.Cut(u, "?")
	if !ok {
		return boundFragment(u)
	}
	query, fragment, hasFragment := strings.Cut(query, "#")
	out := boundFragment(before) + "?" + redactQuery(query)
	if hasFragment {
		out += boundFragment("#" + fragment)
	}
	return out
}

// boundFragment is s with a "#" fragment longer than maxQuery replaced by
// REDACTED as a whole: net/http keeps a raw "#" of a request in the query, and a
// proxy's URL then shows what is behind it as a fragment.
func boundFragment(s string) string {
	if i := strings.IndexByte(s, '#'); i >= 0 && len(s)-i-1 > maxQuery {
		return s[:i+1] + redacted
	}
	return s
}

// redactingProvider hands otelhttp tracers whose spans redact url.full. It
// picks the provider at each span start (parentProvider), so a transport
// built before Setup reports to the helper's provider.
type redactingProvider struct{ embedded.TracerProvider }

func (redactingProvider) Tracer(name string, opts ...trace.TracerOption) trace.Tracer {
	return redactingTracer{name: name, opts: opts}
}

type redactingTracer struct {
	embedded.Tracer
	name string
	opts []trace.TracerOption
}

func (t redactingTracer) Start(ctx context.Context, name string, opts ...trace.SpanStartOption) (context.Context, trace.Span) {
	ctx, span := parentProvider(trace.SpanFromContext(ctx)).Tracer(t.name, t.opts...).Start(ctx, name, opts...)
	// otelhttp sets url.full with span.SetAttributes after Start
	// (transport.go RoundTrip: RequestTraceAttrs); the context keeps the SDK span.
	return ctx, redactingSpan{span}
}

// redactAttrs is attrs with url.full redacted (attrs itself when nothing changes).
func redactAttrs(attrs []attribute.KeyValue) []attribute.KeyValue {
	var out []attribute.KeyValue
	for i, kv := range attrs {
		if kv.Key != urlFullKey {
			continue
		}
		if r := redactURLQuery(kv.Value.AsString()); r != kv.Value.AsString() {
			if out == nil {
				out = append([]attribute.KeyValue(nil), attrs...)
			}
			out[i] = urlFullKey.String(r)
		}
	}
	if out == nil {
		return attrs
	}
	return out
}

type redactingSpan struct{ trace.Span }

// SetStatus keeps the code and drops the description (task A37, coordinator
// ruling R3, 2026-11-19). otelhttp v0.73.0 writes err.Error() there for a
// failed round trip or body (transport.go RoundTrip, wrappedBody), and a *url.Error quotes the
// whole request URL, query included: the credential, signature and session
// token of a presigned URL, which A28 redacts only in url.full. Defense in
// depth (review N5): a custom RoundTripper's error and a body read/write
// error can quote the URL too, and the helper controls none of that text.
// The request context keeps the SDK span, so ReadOnlySpan assertions are not
// affected.
func (s redactingSpan) SetStatus(c codes.Code, _ string) {
	s.Span.SetStatus(c, "")
}

func (s redactingSpan) SetAttributes(kv ...attribute.KeyValue) {
	s.Span.SetAttributes(redactAttrs(kv)...)
}

// maxQueryParamName is the longest parameter name a SERVER span shows.
const maxQueryParamName = 64

// redactServerQuery is a received query without any parameter value
// (specs/semconv-v1.45 design SV-D14 item 3): each part between "&" becomes
// name=REDACTED, or REDACTED as a whole when its name may hide a value — no
// "=", an empty value or one of "=" only (a bare or a padded base64 token), or
// a name that isQueryParamName refuses. A well-formed name is shown as it is:
// a service that puts a secret in a parameter's name still exports it.
//
// The result is bounded (boundQuery).
func redactServerQuery(raw string) string {
	return boundQuery(raw, func(part string) string {
		name, value, _ := strings.Cut(part, "=")
		if strings.Trim(value, "=") == "" || !isQueryParamName(name) {
			return redacted
		}
		return name + "=" + redacted
	})
}

// isQueryParamName reports whether name, as received, can be shown: 1 to
// maxQueryParamName characters of A-Za-z0-9._~[]- and percent-encodings, none
// malformed or hiding a separator. "token%3Dabc=1" decodes to the name
// "token=abc", which is what a client that encodes its query twice sends; a
// "%" left after decoding is a second encoding and is refused too.
func isQueryParamName(name string) bool {
	if name == "" || len(name) > maxQueryParamName {
		return false
	}
	encoded := false
	for i := 0; i < len(name); i++ {
		switch c := name[i]; {
		case 'a' <= c && c <= 'z', 'A' <= c && c <= 'Z', '0' <= c && c <= '9',
			c == '.', c == '_', c == '~', c == '[', c == ']', c == '-':
		case c == '%':
			encoded = true
		default:
			return false
		}
	}
	if !encoded {
		return true
	}
	decoded, err := url.QueryUnescape(name)
	return err == nil && !strings.ContainsAny(decoded, "=&;?#%")
}

// redactServerStart is opts with url.query redacted (opts itself without one).
func redactServerStart(opts []trace.SpanStartOption) []trace.SpanStartOption {
	cfg := trace.NewSpanStartConfig(opts...)
	var attrs []attribute.KeyValue
	for i, kv := range cfg.Attributes() {
		if kv.Key != urlQueryKey {
			continue
		}
		if attrs == nil {
			attrs = append(attrs, cfg.Attributes()...)
		}
		attrs[i] = urlQueryKey.String(redactServerQuery(kv.Value.AsString()))
	}
	if attrs == nil {
		return opts
	}
	// Attributes only add up, so the options are rebuilt: the raw value must
	// not be in any of them.
	out := []trace.SpanStartOption{
		trace.WithAttributes(attrs...),
		trace.WithSpanKind(cfg.SpanKind()),
		trace.WithLinks(cfg.Links()...),
	}
	if ts := cfg.Timestamp(); !ts.IsZero() {
		out = append(out, trace.WithTimestamp(ts))
	}
	if cfg.NewRoot() {
		out = append(out, trace.WithNewRoot())
	}
	return out
}
