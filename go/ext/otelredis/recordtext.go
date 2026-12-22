package otelredis

import (
	"net/url"
	"regexp"
	"strings"
)

// The text of a failure record (contract design D16, amendment of 2026-12-08,
// task A52). A Redis reply quotes what the client sent: the arguments of an
// unknown command, an ACL modifier with its password, a key, a consumer group.
// A credentials provider that fails inside a call can quote a credential. The
// record keeps the text without them. Python (_record_text.py) and Node.js
// (otel-helper credentials.ts, -redis record-text.ts) have the same rules and
// the same test vectors.

const (
	// maxRecordText bounds the text (bytes); the rules read at most maxScan.
	maxRecordText = 4096
	maxScan       = 4 * maxRecordText
	cutMarker     = "... (cut by otel-helper)"
	argsIntro     = "with args beginning with:"
	commandIntro  = "unknown command "
	maxName       = 64
)

// unquotedIntros are what Redis and its search module write before an argument
// they do not quote.
var unquotedIntros = []string{"Unknown option given: ", " near ", "Unknown node ", "node address specified: "}

// recordText is the text of err for its record.
func recordText(err error) string { return cleanText(err.Error()) }

func cleanText(text string) string {
	text, cut := bound(text, maxScan)
	return withoutArguments(maskCredentials(text, cut), cut)
}

// withoutArguments removes the quoted parts of a Redis error text:
//
//   - everything after "with args beginning with:" or one of unquotedIntros
//     becomes one ?;
//   - from an opening quote (', " or `, not inside a word: "can't"; also of a
//     bytes literal, b'x') to the last quote of that kind, or to the end without
//     one, becomes '?'. A value may hold the quote itself;
//   - the only quoted part that stays is a command name: 'get' command, unknown
//     command 'FOO'.
//
// cut: text is the start of a longer one.
func withoutArguments(text string, cut bool) string {
	text, longer := bound(text, maxRecordText)
	cut = cut || longer
	if i := strings.Index(text, argsIntro); i >= 0 {
		text, cut = text[:i+len(argsIntro)]+" ?", false
	}
	for _, intro := range unquotedIntros {
		if i := strings.Index(text, intro); i >= 0 {
			text, cut = text[:i+len(intro)]+"?", false
		}
	}
	var out strings.Builder
	for {
		open := openingQuote(text)
		if open < 0 {
			break
		}
		quote := text[open : open+1]
		rest := text[open+1:]
		end := strings.LastIndex(rest, quote)
		if end < 0 {
			out.WriteString(text[:open] + quote + "?" + quote)
			text = ""
			break
		}
		value, after := rest[:end], rest[end+1:]
		if !isName(value) || !(strings.HasSuffix(text[:open], commandIntro) || strings.HasPrefix(after, " command")) {
			value = "?"
		}
		out.WriteString(text[:open] + quote + value + quote)
		text = after
	}
	out.WriteString(text)
	if cut {
		out.WriteString(cutMarker)
	}
	return out.String()
}

// bound is at most max bytes of text, valid UTF-8, and whether it was longer.
// A cut is never inside a percent escape: a "%" or "%X" left at the end is
// dropped (design D15, amendment 2026-12-09, task A71: the rule of every
// helper failure text).
func bound(text string, max int) (string, bool) {
	if len(text) <= max {
		return strings.ToValidUTF8(text, "\uFFFD"), false
	}
	text = strings.ToValidUTF8(text[:max], "")
	// Until no "%" is among the last two bytes ("%%" leaves none).
	for n := len(text); n >= 1 && (text[n-1] == '%' || n >= 2 && text[n-2] == '%'); n = len(text) {
		if text[n-1] == '%' {
			text = text[:n-1]
		} else {
			text = text[:n-2]
		}
	}
	return text, true
}

// redactedParams are the query parameters of the contract's URL redaction (A28).
var redactedParams = map[string]bool{
	"sig": true, "Signature": true, "AWSAccessKeyId": true, "X-Goog-Signature": true, "X-Amz-Signature": true,
	"X-Amz-Credential": true, "X-Amz-Security-Token": true, "access_token": true, "X-Goog-Credential": true, "GoogleAccessId": true,
}

const credentialNames = `X-Amz-Security-Token|X-Amz-Credential|X-Amz-Signature|X-Goog-Credential|X-Goog-Signature|AWSAccessKeyId|GoogleAccessId|` +
	`(?:aws[_ -]?)?secret[_ -]?access[_ -]?key|(?:aws[_ -]?)?session[_ -]?token|security[_ -]?token|access_token|Credential|Signature`

// credentialQuote is around a JSON name and value, escaped any number of times
// or as HTML: " \" \\\" &quot;.
const credentialQuote = `(?:\\*["']|&quot;|&#34;)?`

var (
	queryParam      = regexp.MustCompile(`([?&](?:amp;)?)([^=&?\s'"#)]{1,128})=[^&\s'"#)]*`)
	credentialRules = []struct {
		pattern *regexp.Regexp
		with    string
	}{
		// A response body the SDK quotes, to the end.
		{regexp.MustCompile(`(?s)(Further retries may succeed:|Deserialization error for body:|Unable to parse datetime value:).*`), `${1} (not shown)`},
		{regexp.MustCompile(`(?s)".*" is not valid JSON`), `"?" is not valid JSON`},
		// An Authorization header, to the end of its line or quote.
		{regexp.MustCompile(`(?i)(authorization` + credentialQuote + `\s*[:=]\s*` + credentialQuote + `)[^"'\\\r\n]+`), `${1}REDACTED`},
		// name=value, name: value, JSON and escaped JSON.
		{regexp.MustCompile(`(?i)(^|[^A-Za-z0-9])(` + credentialNames + `)(` + credentialQuote + `\s*[:=]\s*` + credentialQuote + `)[^\s"'&,;<>()\\]+`), `${1}${2}${3}REDACTED`},
		// XML.
		{regexp.MustCompile(`(?i)(<(?:[A-Za-z0-9_]+:)?(?:` + credentialNames + `)(?:\s[^<>]*)?>)[^<]+`), `${1}REDACTED`},
		// An access key id.
		{regexp.MustCompile(`(^|[^A-Za-z0-9])(?:AKIA|ASIA)[A-Z0-9]{8,}`), `${1}REDACTED`},
		// The user and password of a URL: to the last @ of its authority.
		{regexp.MustCompile(`(://)[^/\s"']*@`), `${1}REDACTED@`},
	}
	// A URL the scan limit cut inside its authority.
	cutAuthority = regexp.MustCompile(`(://)[^/\s"']*$`)
)

// maskCredentials writes REDACTED for the credentials in text. cut: as above.
func maskCredentials(text string, cut bool) string {
	text = queryParam.ReplaceAllStringFunc(text, func(m string) string {
		p := queryParam.FindStringSubmatch(m)
		name, err := url.PathUnescape(p[2])
		if err != nil || !redactedParams[name] {
			return m
		}
		return p[1] + p[2] + "=REDACTED"
	})
	for _, r := range credentialRules {
		text = r.pattern.ReplaceAllString(text, r.with)
	}
	if cut {
		text = cutAuthority.ReplaceAllString(text, "${1}REDACTED")
	}
	return text
}

// openingQuote is the index of the first quote that does not follow a letter or
// a digit, the b of a bytes literal apart, or -1.
func openingQuote(s string) int {
	for i := 0; i < len(s); i++ {
		if (s[i] == '\'' || s[i] == '"' || s[i] == '`') &&
			(i == 0 || !isWord(s[i-1]) || s[i-1] == 'b' && (i == 1 || !isWord(s[i-2]))) {
			return i
		}
	}
	return -1
}

// isWord counts a byte of a non-ASCII character as a letter.
func isWord(c byte) bool {
	return 'a' <= c && c <= 'z' || 'A' <= c && c <= 'Z' || '0' <= c && c <= '9' || c >= 0x80
}

// isName reports whether s has the shape of a command name: get, config|set, FT.SEARCH.
func isName(s string) bool {
	if s == "" || len(s) > maxName {
		return false
	}
	for i := 0; i < len(s); i++ {
		if c := s[i]; c >= 0x80 || !(isWord(c) || c == '_' || c == '.' || c == '|' || c == '-') {
			return false
		}
	}
	return true
}
