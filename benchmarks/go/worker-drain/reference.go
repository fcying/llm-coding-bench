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
	retired                  bool
}

type pool struct {
	now, ticket int
	order       []*job
	byID        map[string]*job
	running     map[int][]*job
}

func (p *pool) dispatch() {
	blocked := make(map[string]bool)
	for _, batch := range p.running {
		blocked[batch[0].key] = true
	}
	for i, head := range p.order {
		if len(p.running) == 2 {
			return
		}
		if head.retired || blocked[head.key] {
			continue
		}
		blocked[head.key] = true
		if head.ready > p.now {
			continue
		}
		p.ticket++
		fmt.Printf(" S%d:", p.ticket)
		var batch []*job
		for _, j := range p.order[i:] {
			if j.key != head.key || j.retired {
				continue
			}
			if j.ready > p.now || len(batch) == 3 {
				break
			}
			j.attempt++
			batch = append(batch, j)
			fmt.Print(j.id)
		}
		p.running[p.ticket] = batch
	}
}

func number(s string) int {
	n, _ := strconv.Atoi(s)
	return n
}

func (p *pool) apply(f []string) {
	j := p.byID[f[1]]
	switch f[0] {
	case "ADD":
		if j != nil && !j.retired {
			fmt.Print("DUP")
			return
		}
		j = &job{id: f[1], key: f[2], deadline: p.now + number(f[3])}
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
		p.now += number(f[1])
		fmt.Print("TICK")
		for _, item := range p.order {
			if !item.retired && item.deadline <= p.now {
				item.retired = true
				fmt.Print(" X", item.id)
			}
		}
	case "END":
		ticket, n := number(f[1]), number(f[2])
		batch := p.running[ticket]
		if batch == nil {
			fmt.Print("STALE")
			return
		}
		delete(p.running, ticket)
		fmt.Print("END")
		for i, item := range batch {
			switch {
			case item.retired:
				fmt.Print(" D", item.id)
			case i < n:
				item.retired = true
				fmt.Print(" OK", item.id)
			case item.attempt == 2:
				item.retired = true
				fmt.Print(" F", item.id)
			default:
				item.ready = p.now + 2
				fmt.Print(" R", item.id)
			}
		}
	}
}

func main() {
	p := pool{byID: make(map[string]*job), running: make(map[int][]*job)}
	s := bufio.NewScanner(os.Stdin)
	for s.Scan() {
		p.apply(strings.Fields(s.Text()))
		p.dispatch()
		fmt.Println()
	}
}
