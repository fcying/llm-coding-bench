package main

import (
	"bufio"
	"fmt"
	"os"
	"strings"
)

type table map[string][]string

func clone(src table) table {
	dst := make(table, len(src))
	for r, backends := range src {
		dst[r] = append([]string(nil), backends...)
	}
	return dst
}

func main() {
	live := make(table)
	saved := make(map[string]table)
	s := bufio.NewScanner(os.Stdin)
	for s.Scan() {
		f := strings.Fields(s.Text())
		key := f[1]
		switch f[0] {
		case "ADD":
			live[key] = append(live[key], f[2])
		case "HEAD":
			if len(live[key]) != 0 {
				live[key][0] = f[2]
			}
		case "COPY":
			if src := live[f[2]]; len(src) > 0 {
				live[key] = append([]string(nil), src...)
			}
		case "DROP":
			delete(live, key)
		case "SAVE":
			saved[key] = clone(live)
		case "LOAD":
			if snapshot, ok := saved[key]; ok {
				live = clone(snapshot)
			}
		case "SHOW":
			if len(live[key]) == 0 {
				fmt.Println("-")
			} else {
				fmt.Println(strings.Join(live[key], ""))
			}
		}
	}
}
