package main

import (
	"bufio"
	"fmt"
	"os"
	"strconv"
	"strings"
)

type partition struct {
	next int
	acks map[int]bool
}

func (p *partition) apply(fields []string) string {
	if fields[0] == "RESET" {
		clear(p.acks)
		return "RESET"
	}
	n, _ := strconv.Atoi(fields[2])
	if n < p.next {
		return "OLD"
	}
	acked, seen := p.acks[n]
	if fields[0] == "SEND" {
		if seen {
			return "DUP"
		}
		p.acks[n] = false
		return "NEW"
	}
	if !seen {
		return "MISSING"
	}
	if acked {
		return "DUP"
	}
	p.acks[n] = true
	for p.acks[p.next] {
		delete(p.acks, p.next)
		p.next++
	}
	return "OK"
}

func main() {
	partitions := make(map[string]*partition)
	s := bufio.NewScanner(os.Stdin)
	for s.Scan() {
		fields := strings.Fields(s.Text())
		key := fields[1]
		p := partitions[key]
		if p == nil {
			p = &partition{acks: make(map[int]bool)}
			partitions[key] = p
		}
		result := p.apply(fields)
		fmt.Println(result, p.next)
	}
}
