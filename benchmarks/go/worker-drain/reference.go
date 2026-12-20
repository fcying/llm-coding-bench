package main

import (
	"bufio"
	"fmt"
	"os"
	"strconv"
	"strings"
)

type job struct {
	id, key                  string
	deadline, ready, attempt int
	running, retired         bool
}

type pool struct {
	now, busy int
	order     []*job
	byID      map[string]*job
}

func (p *pool) dispatch() {
	blocked := make(map[string]bool)
	for _, j := range p.order {
		if p.busy == 2 {
			return
		}
		if j.retired && !j.running {
			continue
		}
		if blocked[j.key] {
			continue
		}
		blocked[j.key] = true
		if j.running || j.ready > p.now {
			continue
		}
		j.attempt++
		j.running = true
		p.busy++
		fmt.Printf(" S%s%d", j.id, j.attempt)
	}
}

func (p *pool) apply(f []string) {
	j := p.byID[f[1]]
	switch f[0] {
	case "ADD":
		if j != nil {
			fmt.Print("DUP")
			return
		}
		ttl, _ := strconv.Atoi(f[3])
		j = &job{id: f[1], key: f[2], deadline: p.now + ttl}
		p.byID[j.id] = j
		p.order = append(p.order, j)
		fmt.Print("ADD")
	case "CANCEL":
		if j == nil || j.retired {
			fmt.Print("MISS")
			return
		}
		j.retired = true
		fmt.Print("CANCEL")
	case "TICK":
		delta, _ := strconv.Atoi(f[1])
		p.now += delta
		fmt.Print("TICK")
		for _, item := range p.order {
			if !item.retired && item.deadline <= p.now {
				item.retired = true
				fmt.Print(" X", item.id)
			}
		}
	case "END":
		attempt, _ := strconv.Atoi(f[2])
		if j == nil || !j.running || j.attempt != attempt {
			fmt.Print("STALE")
			return
		}
		j.running = false
		p.busy--
		switch {
		case j.retired:
			fmt.Print("DRAIN")
		case f[3] == "OK":
			j.retired = true
			fmt.Print("DONE")
		case attempt == 1:
			j.ready = p.now + 2
			fmt.Print("RETRY")
		default:
			j.retired = true
			fmt.Print("FAILED")
		}
	}
}

func main() {
	p := pool{byID: make(map[string]*job)}
	s := bufio.NewScanner(os.Stdin)
	for s.Scan() {
		p.apply(strings.Fields(s.Text()))
		p.dispatch()
		fmt.Println()
	}
}
