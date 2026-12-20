package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"maps"
	"os"
	"sort"
	"strconv"
	"strings"
)

type config struct {
	rev     int
	enabled bool
	weights map[string]int
}

type object map[string]json.RawMessage

func validName(s string) bool {
	return len(s) == 1 && s[0] >= 'a' && s[0] <= 'z'
}

func number(raw json.RawMessage, low, high int) (int, bool) {
	n, err := strconv.Atoi(string(raw))
	return n, err == nil && raw[0] != '-' && n >= low && n <= high
}

func (c *config) apply(line []byte) string {
	var patch object
	if json.Unmarshal(line, &patch) != nil || patch == nil {
		return "SCHEMA"
	}
	next := *c
	next.weights = maps.Clone(c.weights)
	want := c.rev
	for field, raw := range patch {
		switch field {
		case "rev":
			var ok bool
			want, ok = number(raw, 0, 999)
			if !ok {
				return "SCHEMA"
			}
		case "enabled":
			if string(raw) != "true" && string(raw) != "false" {
				return "SCHEMA"
			}
			next.enabled = string(raw) == "true"
		case "target":
			var name string
			if patch["weights"] != nil || json.Unmarshal(raw, &name) != nil || !validName(name) {
				return "SCHEMA"
			}
			next.weights = map[string]int{name: 100}
		case "weights":
			if string(raw) == "null" {
				clear(next.weights)
				continue
			}
			var changes object
			if json.Unmarshal(raw, &changes) != nil {
				return "SCHEMA"
			}
			for name, value := range changes {
				if !validName(name) {
					return "SCHEMA"
				}
				if string(value) == "null" {
					delete(next.weights, name)
					continue
				}
				n, ok := number(value, 1, 100)
				if !ok {
					return "SCHEMA"
				}
				next.weights[name] = n
			}
		default:
			return "SCHEMA"
		}
	}
	if want != c.rev {
		return "STALE"
	}
	sum := 0
	for _, n := range next.weights {
		sum += n
	}
	if len(next.weights) > 3 || sum > 100 || (next.enabled && sum != 100) {
		return "POLICY"
	}
	if next.enabled != c.enabled || !maps.Equal(next.weights, c.weights) {
		next.rev++
		*c = next
	}
	return "OK"
}

func main() {
	c := config{weights: make(map[string]int)}
	s := bufio.NewScanner(os.Stdin)
	for s.Scan() {
		status := c.apply(s.Bytes())
		flag := "OFF"
		if c.enabled {
			flag = "ON"
		}
		var pairs []string
		for name, n := range c.weights {
			pairs = append(pairs, name+":"+strconv.Itoa(n))
		}
		sort.Strings(pairs)
		out := "-"
		if len(pairs) > 0 {
			out = strings.Join(pairs, ",")
		}
		fmt.Println(status, c.rev, flag, out)
	}
}
