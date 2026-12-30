package contractspec

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestBoundedRegularFile(t *testing.T) {
	dir := t.TempDir()
	file := filepath.Join(dir, "input")
	if err := os.WriteFile(file, nil, 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.Truncate(file, maxBytes); err != nil {
		t.Fatal(err)
	}
	if b, err := ReadFile(file); err != nil || len(b) != maxBytes {
		t.Fatalf("boundary: length=%d, error=%v", len(b), err)
	}
	link := filepath.Join(dir, "link")
	if err := os.Symlink(file, link); err != nil {
		t.Fatal(err)
	}
	for _, p := range []string{link, dir, filepath.Join(dir, "missing")} {
		if _, err := ReadFile(p); err == nil {
			t.Errorf("accepted %s", p)
		}
	}
	if err := os.Truncate(file, maxBytes+1); err != nil {
		t.Fatal(err)
	}
	if _, err := ReadFile(file); err == nil {
		t.Fatal("accepted oversized file")
	}
}

func TestExternalSchemasDisabled(t *testing.T) {
	// An unresolvable external reference must never reach a network loader.
	if _, err := (offlineSchema{}).Load("https://example.invalid/schema"); err == nil {
		t.Fatal("external schema enabled")
	}
	if _, err := CompileSchema([]byte(`{"type":"object"}`)); err == nil {
		t.Fatal("missing canonical schema identity")
	}
}

func TestPreflight(t *testing.T) {
	// No syntax-dependent shortcuts. Malformed input and other documents
	// must be bounded before yaml.v3 starts constructing even the first tree.
	for _, body := range []string{
		"---\nx: 0\n---\ny: " + strings.Repeat("[", 257),
		strings.Repeat("x: [1]\n", 257),
		"\ufeff%TAG !t! tag:example.invalid,2026:\n",
		strings.Repeat(",", 65537),
		strings.Repeat("? ", 65),
	} {
		if preflight([]byte(body)) != errStructure {
			t.Error("preflight missed a structural limit")
		}
	}
	for _, sep := range []string{"\r", "\n", "\u0085", "\u2028", "\u2029"} {
		if preflight([]byte("x:"+sep+strings.Repeat(" ", 65)+"y")) != errStructure {
			t.Error("missed indentation after a YAML line break")
		}
	}
	if preflight([]byte{0xff, 0xfe, 'x', 0}) == nil {
		t.Error("accepted UTF-16")
	}
}

func TestExpandedBudget(t *testing.T) {
	var wide strings.Builder
	for i := 0; i < 2049; i++ {
		fmt.Fprintf(&wide, "k%d: true\n", i)
	}
	for _, body := range []string{
		wide.String(),
		"x: " + strings.Repeat("[", 65) + "0" + strings.Repeat("]", 65),
		"a: &a " + strings.Repeat("x", 65536) + "\nb: [" + strings.Repeat("*a,", 64) + "]",
	} {
		if preflight([]byte(body)) != nil {
			t.Fatal("fixture did not reach the expanded budget check")
		}
		if _, err := Decode([]byte(body)); err != errStructure {
			t.Fatalf("unexpected expansion result: %v", err)
		}
	}
	if _, err := Decode([]byte("a: &a [read]\nb: *a")); err != nil {
		t.Fatal(err)
	}
}

// A large repository repeats hyphenated names in its service IDs, resource
// names and evidence paths. These hyphens cannot start YAML sequence entries.
func TestPreflightHyphenatedNames(t *testing.T) {
	body := "items:\n" + strings.Repeat("  - "+strings.Repeat("a-B-1-", 11)+"z\n", 2000)
	doc, err := Decode([]byte(body))
	if err != nil {
		t.Fatal(err)
	}
	if got := len(doc["items"].([]any)); got != 2000 {
		t.Fatalf("decoded %d items", got)
	}
	// Count every sequence marker and line break. Keep the exact boundary
	// even when there are identifier hyphens on every line.
	atLimit := strings.Repeat("- a-b\n", 32768)
	if preflight([]byte(atLimit)) != nil {
		t.Fatal("rejected the structural boundary")
	}
	for _, suffix := range []string{"-", "a-", "-a", "a--b", "a-β", "é-b", "a- ", "a-\n", ":", ","} {
		if preflight([]byte(atLimit+suffix)) != errStructure {
			t.Errorf("missed structural punctuation %q", suffix)
		}
	}
	if preflight([]byte(strings.Repeat("a-", 65)+"b")) != errStructure {
		t.Fatal("line limit must still charge every hyphen")
	}
}

func TestValidateForCIPartialCoverage(t *testing.T) {
	schemaPath := os.Getenv("INVENTORY_CONTRACT_SCHEMA")
	if schemaPath == "" {
		t.Skip("set INVENTORY_CONTRACT_SCHEMA to the reviewed teric-meta file")
	}
	const repo = "teric-io/api"
	const complete = `contract_version: "1.1"
project: demo
repository: teric-io/api
updated_at: "2026-12-26"
dependency_spec:
  coverage: complete
  checks:
    events:
      subject: service:api
      target: stream:EVENTS
      category: runtime
      expect: required
      protected: false
      target_repo: teric-io/home-k3s
      purpose: Publish events.
      evidence: teric-io/api@0123456789012345678901234567890123456789:main.go:30
`
	dir := t.TempDir()
	file := filepath.Join(dir, "infra.contracts.yaml")
	write := func(body string) {
		t.Helper()
		if err := os.WriteFile(file, []byte(body), 0600); err != nil {
			t.Fatal(err)
		}
	}

	write(complete)
	spec, warning, err := ValidateForCI(schemaPath, repo, file)
	if err != nil || warning != "" || spec.Coverage != "complete" {
		t.Fatalf("complete contract: coverage=%s warning=%q err=%v", spec.Coverage, warning, err)
	}

	partial := strings.Replace(complete, "coverage: complete", "coverage: partial", 1)
	write(partial)
	spec, warning, err = ValidateForCI(schemaPath, repo, file)
	if err != nil || spec.Coverage != "partial" {
		t.Fatalf("partial contract rejected: coverage=%s err=%v", spec.Coverage, err)
	}
	if !strings.Contains(warning, "coverage partial") || !strings.Contains(warning, "open coverage gaps") {
		t.Fatalf("partial warning missing gaps: %q", warning)
	}
	if strings.Contains(warning, "Publish events") || strings.Contains(warning, "sensitive") {
		t.Fatalf("warning disclosed contract text: %q", warning)
	}
	if _, err := ValidateFile(schemaPath, repo, file); err == nil || err.Error() != "migration incomplete" {
		t.Fatalf("completeness check lost: %v", err)
	}

	planned := strings.Replace(partial, "expect: required", "expect: planned", 1)
	write(planned)
	_, warning, err = ValidateForCI(schemaPath, repo, file)
	if err != nil || !strings.Contains(warning, "planned checks: 1") || strings.Contains(warning, "events") {
		t.Fatalf("planned gap omitted: warning=%q err=%v", warning, err)
	}

	const exception = `ccr_exceptions:
  - rule: M10
    reason: sensitive
    approver: owner
    plan: https://github.com/teric-io/teric-planning/pull/123
`
	valid := exception + "    expires: " + time.Now().UTC().AddDate(0, 0, 7).Format(time.DateOnly) + "\n"
	for _, body := range []string{partial, complete} {
		write(body + exception)
		if _, _, err := ValidateForCI(schemaPath, repo, file); err != nil {
			t.Fatal("standing exception without expiry", err)
		}
		write(body + valid)
		if _, _, err := ValidateForCI(schemaPath, repo, file); err != nil {
			t.Fatal(err)
		}
		write(body + exception + "    expires: 2999-01-01\n")
		if _, _, err := ValidateForCI(schemaPath, repo, file); err != nil {
			t.Fatal("explicit future expiry", err)
		}
		for _, bad := range []string{
			exception + "    expires: 2020-01-02\n",
			exception + "    expires: 2027-02-29\n",
			exception + "    expires: yesterday\n",
			strings.Replace(valid, "M10", "M13", 1),
			strings.Replace(valid, "    approver: owner\n", "", 1),
			strings.Replace(valid, "https://github.com", "not-a-link", 1),
			strings.Replace(valid, "reason: sensitive", "reason: ' '", 1),
			valid + strings.TrimPrefix(exception, "ccr_exceptions:\n") + "    expires: 2020-01-02\n",
		} {
			write(body + bad)
			if _, warning, err := ValidateForCI(schemaPath, repo, file); err == nil || warning != "" || strings.Contains(err.Error(), "sensitive") {
				t.Fatal("accepted or exposed invalid CCR exception")
			}
		}
		write(body + strings.Replace(exception, "ccr_exceptions:", "ccr_exception_history:", 1))
		if _, _, err := ValidateForCI(schemaPath, repo, file); err != nil {
			t.Fatal("history is not an active exception", err)
		}
	}

	write("contract_version: '1.0'\nrepository: teric-io/api\n")
	if _, _, err := ValidateForCI(schemaPath, repo, file); err == nil {
		t.Fatal("accepted legacy contract")
	}
	write(strings.Replace(complete, "2026-12-26", "2026-02-30", 1))
	if _, _, err := ValidateForCI(schemaPath, repo, file); err == nil {
		t.Fatal("accepted invalid date")
	}
	write(complete + "password: sensitive\n")
	if _, _, err := ValidateForCI(schemaPath, repo, file); err == nil || strings.Contains(err.Error(), "sensitive") {
		t.Fatal("accepted or disclosed secret field")
	}

	const standingExample = `ccr_exceptions:
  - rule: M9
    workload: example-workload
    reason: Existing workload lacks preStop drain
    approver: platform-team
`
	write(complete + standingExample)
	if _, _, err := ValidateForCI(schemaPath, repo, file); err != nil {
		t.Fatal("rejected standing exception example", err)
	}
	write(partial + standingExample)
	if _, warning, err := ValidateForCI(schemaPath, repo, file); err != nil || warning == "" {
		t.Fatal("rejected partial contract with standing exception example", err)
	}
	write(complete + standingExample + "    plan: not-a-link\n")
	if _, _, err := ValidateForCI(schemaPath, repo, file); err == nil {
		t.Fatal("accepted malformed plan link")
	}
}

func TestCIExceptionWindow(t *testing.T) {
	// No external schema is needed for the date-boundary tests.
	now := time.Date(2026, 12, 29, 22, 30, 0, 0, time.FixedZone("MST", -7*3600))
	for _, tc := range []struct {
		expiry any
		ok     bool
	}{
		{"2026-12-29", false}, {"2026-12-30", true}, {"2027-03-30", true}, {"2027-03-31", true},
		{"2999-01-01", true}, {true, false}, {nil, false}, {"2027-02-29", false}, {"2026-12-31T00:00:00Z", false},
	} {
		row := map[string]any{"rule": "M12", "reason": "Compatibility window", "approver": "owner", "plan": "https://github.com/teric-io/teric-planning/pull/123", "expires": tc.expiry}
		if (validateExceptions([]any{row}, now) == nil) != tc.ok {
			t.Errorf("unexpected result for %v", tc.expiry)
		}
	}
	standing := map[string]any{"rule": "M12", "reason": "Compatibility window", "approver": "owner", "plan": "https://github.com/teric-io/teric-planning/pull/123"}
	if err := validateExceptions([]any{standing}, now); err != nil {
		t.Fatal("standing exception without expiry", err)
	}
	example := map[string]any{"rule": "M9", "workload": "example-workload", "reason": "Existing workload lacks preStop drain", "approver": "platform-team"}
	if err := validateExceptions([]any{example}, now); err != nil {
		t.Fatal("rejected standing exception example", err)
	}
	example["plan"] = "not-a-link"
	if err := validateExceptions([]any{example}, now); err == nil {
		t.Fatal("accepted malformed plan link")
	}
}
