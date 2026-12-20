package main

import (
	"bufio"
	"fmt"
	"os"
	"regexp"
	"strconv"
)

var duration = regexp.MustCompile(`^([0-9]+)(ms|(\.([0-9]{1,3}))?s)?$`)

func parse(line string) string {
	if line == "off" {
		return "TIMEOUT=off"
	}
	m := duration.FindStringSubmatch(line)
	if m == nil {
		return "ERR syntax"
	}
	n, err := strconv.Atoi(m[1])
	if err != nil || n > 60000 {
		return "ERR range"
	}
	if m[2] == "" && n == 0 {
		return "TIMEOUT=off"
	}
	if m[2] != "" && m[2] != "ms" {
		fraction, _ := strconv.Atoi((m[4] + "000")[:3])
		n = n*1000 + fraction
	}
	if n == 0 || n > 60000 {
		return "ERR range"
	}
	return "TIMEOUT=" + strconv.Itoa(n)
}

func main() {
	s := bufio.NewScanner(os.Stdin)
	for s.Scan() {
		fmt.Println(parse(s.Text()))
	}
}
