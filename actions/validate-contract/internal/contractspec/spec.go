// Package contractspec validates a single Teric infrastructure contract against
// a trusted local schema. It has no inventory, cloud, or cluster dependencies.
package contractspec

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/url"
	"os"
	"regexp"
	"sort"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/santhosh-tekuri/jsonschema/v6"
	"gopkg.in/yaml.v3"
)

const maxBytes = 4 << 20

var contractRepo = regexp.MustCompile(`^teric-io/[a-zA-Z0-9_.-]+$`)

// ReadFile limits memory before parsing and rejects links, pipes and directories.
// The caller must control the parent directory and the schema revision.
func ReadFile(path string) ([]byte, error) {
	before, err := os.Lstat(path)
	if err != nil {
		return nil, err
	}
	if !before.Mode().IsRegular() || before.Size() > maxBytes {
		return nil, fmt.Errorf("expected a regular file of at most 4 MiB")
	}
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()
	after, err := f.Stat()
	if err != nil || !os.SameFile(before, after) {
		return nil, fmt.Errorf("input changed during validation")
	}
	b, err := io.ReadAll(io.LimitReader(f, maxBytes+1))
	if err != nil {
		return nil, err
	}
	if len(b) > maxBytes {
		return nil, fmt.Errorf("file exceeds 4 MiB")
	}
	return b, nil
}

// Infrastructure contracts are untrusted data. Only a local, reviewed schema
// is executable validation policy. Never follow links from a repository.
type offlineSchema struct{}

func (offlineSchema) Load(string) (any, error) {
	return nil, fmt.Errorf("external schemas are disabled")
}

func LoadSchema(path string) (*jsonschema.Schema, error) {
	b, err := ReadFile(path)
	if err != nil {
		return nil, err
	}
	return CompileSchema(b)
}

func CompileSchema(b []byte) (*jsonschema.Schema, error) {
	var doc map[string]any
	if json.Unmarshal(b, &doc) != nil || doc["$schema"] != "https://json-schema.org/draft/2020-12/schema" || doc["$id"] != "https://github.com/teric-io/teric-meta/blob/main/architecture/schema/infra.contracts.schema.json" {
		return nil, fmt.Errorf("expected the teric-meta infrastructure contract schema")
	}
	compiler := jsonschema.NewCompiler()
	compiler.UseLoader(offlineSchema{})
	compiler.AssertFormat()
	id := doc["$id"].(string)
	if err := compiler.AddResource(id, doc); err != nil {
		return nil, err
	}
	return compiler.Compile(id)
}

type Check struct {
	Subject, Target, Category, Expect, Purpose, Evidence string
	TargetRepo                                           string `json:"target_repo"`
	Protected                                            bool
}
type Spec struct {
	Coverage string
	Checks   map[string]Check
}

var errStructure = fmt.Errorf("contract YAML exceeds structural limits")
var errMapping = fmt.Errorf("expected one unambiguous YAML mapping (max 4 MiB)")

func asciiAlnum(b byte) bool {
	return 'a' <= b && b <= 'z' || 'A' <= b && b <= 'Z' || '0' <= b && b <= '9'
}

// yaml.v3 builds a tree before it returns the first Node. Bound its input
// without parsing or trusting quotes, comments or balanced delimiters.
// Count all flow openings (never refund a closing delimiter), block indentation,
// compact block indicators per line, and structural punctuation across the file.
// Require UTF-8 so a UTF-16 BOM cannot bypass the scanner.
func preflight(b []byte) error {
	if len(b) > maxBytes || !utf8.Valid(b) {
		return errMapping
	}
	leading := true
	indent, compact, opens, marks := 0, 0, 0, 0
	for i, r := range string(b) {
		switch r {
		case '\n', '\r', '\u0085', '\u2028', '\u2029':
			leading, indent, compact = true, 0, 0
			marks++
		case ' ', '\t', '\ufeff':
			if leading {
				indent++
			}
		default:
			// A %TAG directive could copy a long URI prefix into every tag.
			if leading && r == '%' {
				return errStructure
			}
			leading = false
			switch r {
			case '[', '{':
				opens++
			case '-', '?', ':':
				compact++
			case ']', '}', ',', '&', '*', '!', '|', '>':
			default:
				continue
			}
			// A hyphen between ASCII letters or digits cannot introduce
			// a sequence or separate documents. The line limit above
			// still charges every hyphen, including those in identifiers.
			if r != '-' || i == 0 || i+1 == len(b) || !asciiAlnum(b[i-1]) || !asciiAlnum(b[i+1]) {
				marks++
			}
		}
		if indent > 64 || compact > 64 || opens > 256 || marks > 65536 {
			return errStructure
		}
	}
	return nil
}

// Walk the expanded document before Node.Decode. Charge every alias use,
// including repeated scalar bytes. The depth limit also terminates cycles.
type budget struct {
	nodes, bytes int
}

func (left *budget) visit(n *yaml.Node, depth int) error {
	left.nodes--
	left.bytes -= len(n.Value)
	if depth > 64 || left.nodes < 0 || left.bytes < 0 {
		return errStructure
	}
	switch n.Kind {
	case yaml.MappingNode:
		// yaml.v3 compares all pairs of keys when decoding a mapping.
		if len(n.Content) > 2*2048 {
			return errStructure
		}
		seen := map[string]bool{}
		for i := 0; i < len(n.Content); i += 2 {
			k := n.Content[i]
			if k.Kind != yaml.ScalarNode || k.Tag != "!!str" || seen[k.Value] {
				return errMapping
			}
			seen[k.Value] = true
		}
	case yaml.AliasNode:
		if n.Alias == nil {
			return errMapping
		}
		return left.visit(n.Alias, depth+1)
	case yaml.DocumentNode, yaml.SequenceNode:
	case yaml.ScalarNode:
		switch n.Tag {
		case "!!timestamp":
			n.Tag = "!!str"
		case "!!str", "!!int", "!!float", "!!bool", "!!null":
		default:
			return errMapping
		}
	default:
		return errMapping
	}
	for _, child := range n.Content {
		if err := left.visit(child, depth+1); err != nil {
			return err
		}
	}
	return nil
}

// Decode bounds both the legacy inventory reader and schema validation.
func Decode(b []byte) (map[string]any, error) {
	if err := preflight(b); err != nil {
		return nil, err
	}
	decoder := yaml.NewDecoder(bytes.NewReader(b))
	var root, extra yaml.Node
	if decoder.Decode(&root) != nil || decoder.Decode(&extra) != io.EOF {
		return nil, errMapping
	}
	left := budget{nodes: 65536, bytes: maxBytes}
	if err := left.visit(&root, 0); err != nil {
		return nil, err
	}
	var doc map[string]any
	if root.Decode(&doc) != nil || doc == nil {
		return nil, errMapping
	}
	return doc, nil
}

var fieldName = regexp.MustCompile(`^[a-z0-9_-]{1,80}$`)

// Report the failing field without echoing values, source lines or parser
// exceptions. Even a malformed contract may contain sensitive material.
func schemaProblem(err error) error {
	v, ok := err.(*jsonschema.ValidationError)
	if !ok {
		return fmt.Errorf("schema mismatch")
	}
	for len(v.Causes) > 0 {
		v = v.Causes[0]
	}
	var path []string
	for _, part := range v.InstanceLocation {
		if !fieldName.MatchString(part) {
			part = "?"
		}
		path = append(path, part)
	}
	return fmt.Errorf("schema mismatch at /%s (%T)", strings.Join(path, "/"), v.ErrorKind)
}

// Parse allows legacy and partial results for migration reporting. Use
// ValidateForCI for a CI pass/fail decision and ValidateFile when completeness
// is required.
func Parse(schema *jsonschema.Schema, repo string, b []byte) (Spec, error) {
	doc, err := Decode(b)
	if err != nil {
		return Spec{}, err
	}
	return parseDocument(schema, repo, doc)
}

func parseDocument(schema *jsonschema.Schema, repo string, doc map[string]any) (Spec, error) {
	var spec Spec
	if doc["repository"] != repo || !contractRepo.MatchString(repo) {
		return spec, fmt.Errorf("repository mismatch")
	}
	// Identify old files for migration only. They cannot pass validation.
	if _, exists := doc["dependency_spec"]; doc["contract_version"] == "1.0" && !exists {
		spec.Coverage = "legacy"
		return spec, nil
	}
	if schema == nil {
		return spec, fmt.Errorf("central schema unavailable")
	}
	if err := schema.Validate(doc); err != nil {
		return spec, schemaProblem(err)
	}
	raw, err := json.Marshal(doc["dependency_spec"])
	if err != nil || json.Unmarshal(raw, &spec) != nil || spec.Checks == nil {
		return spec, fmt.Errorf("invalid dependency_spec")
	}
	seen := map[[3]string]string{}
	ids := make([]string, 0, len(spec.Checks))
	for id := range spec.Checks {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	for _, id := range ids {
		x := spec.Checks[id]
		if strings.HasPrefix(x.Subject, "repo:") && x.Subject != "repo:"+strings.TrimPrefix(repo, "teric-io/") {
			return spec, fmt.Errorf("foreign subject at %s", id)
		}
		if strings.HasPrefix(x.Target, "repo:") && "teric-io/"+strings.TrimPrefix(x.Target, "repo:") != x.TargetRepo {
			return spec, fmt.Errorf("target repository mismatch at %s", id)
		}
		if x.Target == x.Subject {
			return spec, fmt.Errorf("self reference at %s", id)
		}
		key := [3]string{x.Subject, x.Category, x.Target}
		if prior := seen[key]; prior != "" {
			return spec, fmt.Errorf("duplicate or contradictory checks %s and %s", prior, id)
		}
		seen[key] = id
	}
	return spec, nil
}

// ValidateFile rejects legacy and incomplete contracts. Only migration
// failures return a nonempty Spec so the inventory can report coverage.
func ValidateFile(schemaPath, repo, path string) (Spec, error) {
	spec, _, err := parseFile(schemaPath, repo, path)
	if err != nil {
		return Spec{}, err
	}
	if spec.Coverage != "complete" {
		return spec, fmt.Errorf("migration incomplete")
	}
	return spec, nil
}

// ValidateForCI accepts a valid version 1.1 contract. Partial coverage is
// allowed during the INFRA-040 migration with a fixed warning and a count
// of planned checks. Legacy contracts and other
// validation errors still fail. Completeness remains available through
// ValidateFile and Parse.
func ValidateForCI(schemaPath, repo, path string) (Spec, string, error) {
	spec, doc, err := parseFile(schemaPath, repo, path)
	if err != nil {
		return Spec{}, "", err
	}
	if rows, present := doc["ccr_exceptions"]; present {
		if err := validateExceptions(rows, time.Now()); err != nil {
			return Spec{}, "", err
		}
	}
	switch spec.Coverage {
	case "complete":
		return spec, "", nil
	case "partial":
		return spec, partialCoverageWarning(spec), nil
	default:
		return spec, "", fmt.Errorf("migration incomplete")
	}
}

func parseFile(schemaPath, repo, path string) (Spec, map[string]any, error) {
	schema, err := LoadSchema(schemaPath)
	if err != nil {
		return Spec{}, nil, err
	}
	b, err := ReadFile(path)
	if err != nil {
		return Spec{}, nil, err
	}
	doc, err := Decode(b)
	if err != nil {
		return Spec{}, nil, err
	}
	spec, err := parseDocument(schema, repo, doc)
	return spec, doc, err
}

var ccrRule = regexp.MustCompile(`^M([1-9]|1[0-2])$`)

// Check active declarations only. Home verifies the actual owner approval,
// its original date and its scope. History cannot authorize a rollout.
func validateExceptions(value any, now time.Time) error {
	rows, ok := value.([]any)
	if !ok {
		return fmt.Errorf("invalid ccr_exceptions")
	}
	today := now.UTC().Truncate(24 * time.Hour)
	for i, row := range rows {
		entry, _ := row.(map[string]any)
		text := func(key string) string { v, _ := entry[key].(string); return v }
		if !ccrRule.MatchString(text("rule")) || strings.TrimSpace(text("approver")) == "" ||
			strings.TrimSpace(text("reason")) == "" {
			return fmt.Errorf("invalid ccr_exceptions entry %d", i)
		}
		if raw, present := entry["plan"]; present {
			planText, ok := raw.(string)
			plan, err := url.Parse(planText)
			if !ok || err != nil || plan.Scheme != "https" || plan.Hostname() == "" || plan.User != nil || plan.Path == "" {
				return fmt.Errorf("invalid ccr_exceptions entry %d", i)
			}
		}
		if raw, present := entry["expires"]; present {
			expiresText, ok := raw.(string)
			expires, err := time.Parse(time.DateOnly, expiresText)
			if !ok || err != nil || expires.Before(today) {
				return fmt.Errorf("ccr_exceptions entry %d has an expired or invalid expiry", i)
			}
		}
	}
	return nil
}

// Do not print identifiers or other caller-supplied text in a workflow.
func partialCoverageWarning(spec Spec) string {
	planned := 0
	for _, check := range spec.Checks {
		if check.Expect == "planned" {
			planned++
		}
	}
	return fmt.Sprintf("warning: version 1.1 contract has dependency_spec.coverage partial during INFRA-040 migration; open coverage gaps remain; planned checks: %d", planned)
}
