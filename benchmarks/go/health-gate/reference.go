package main

import (
	"bufio"
	"fmt"
	"os"
	"strings"
)

func status(line string) string {
	result := "UNKNOWN"
	for _, probe := range strings.Fields(line) {
		switch probe {
		case "UP":
			if result == "UNKNOWN" {
				result = "READY"
			}
		case "DOWN":
			result = "BLOCKED"
		case "SKIP":
		default:
			return "INVALID"
		}
	}
	return result
}

func main() {
	s := bufio.NewScanner(os.Stdin)
	for s.Scan() {
		fmt.Println(status(s.Text()))
	}
}
