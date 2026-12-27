// Command validate-contract validates one repository contract in CI.
package main

import (
	"fmt"
	"os"
	"path/filepath"

	"github.com/teric-io/teric-ops/internal/contractspec"
)

func run(args []string) error {
	if len(args) != 3 || filepath.Base(args[2]) != "infra.contracts.yaml" {
		return fmt.Errorf("usage: validate-contract SCHEMA teric-io/REPO PATH/infra.contracts.yaml")
	}
	_, err := contractspec.ValidateFile(args[0], args[1], args[2])
	return err
}

func main() {
	if err := run(os.Args[1:]); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	fmt.Println("Complete infrastructure contract validated")
}
