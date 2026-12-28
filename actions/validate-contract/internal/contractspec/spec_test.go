package contractspec

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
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
