package main

import (
	"bufio"
	"fmt"
	"os"
	"strings"
)

type fetch struct {
	id, key string
	count   int
}
type sub struct {
	job    *fetch
	parent *sub
	moved  bool
	box    chan string
}

var current = map[string]*fetch{}
var jobs = map[string]*fetch{}
var subs = map[string]*sub{}

func (j *fetch) drop() {
	j.count--
	if j.count == 0 && current[j.key] == j {
		delete(current, j.key)
	}
}

func (s *sub) end() {
	s.job.drop()
	s.job = nil
	close(s.box)
}

func sweep() {
	for _, s := range subs {
		if s.job == nil {
			continue
		}
		for p := s.parent; p != nil; p = p.parent {
			if p.job == nil {
				s.end()
				break
			}
		}
	}
}

func handle(f []string) string {
	id := f[1]
	s, j := subs[id], jobs[id]
	switch f[0] {
	case "SUB":
		if s != nil {
			return "DUP"
		}
		var p *sub
		if len(f) == 4 {
			p = subs[f[3]]
			if p == nil || p.job == nil {
				return "MISS"
			}
		}
		k := f[2]
		j = current[k]
		status := "JOIN "
		if j == nil {
			j = &fetch{id: id, key: k}
			current[k], jobs[id] = j, j
			status = "START "
		}
		j.count++
		subs[id] = &sub{job: j, parent: p, box: make(chan string, 1)}
		return status + j.id
	case "FORGET":
		if current[id] == nil {
			return "MISS"
		}
		delete(current, id)
		return "DETACHED"
	case "CANCEL":
		if s == nil || s.job == nil {
			return "MISS"
		}
		s.end()
		sweep()
		return "CANCELED"
	case "RETRY", "FINISH":
		if j == nil || j.count == 0 {
			return "STALE"
		}
		to := current[j.key]
		for _, w := range subs {
			if w.job != j {
				continue
			}
			if f[0] == "RETRY" {
				if to != nil && to != j && !w.moved {
					j.drop()
					to.count++
					w.job, w.moved = to, true
					continue
				}
				w.box <- "ERROR"
			} else {
				w.box <- f[2]
			}
			w.end()
		}
		sweep()
		return "SENT"
	case "READ":
		if s == nil {
			return "UNKNOWN"
		}
		select {
		case v, ok := <-s.box:
			if !ok {
				return "CLOSED"
			}
			return v
		default:
			return "WAIT"
		}
	default: // CHECK
		if j == nil {
			return "UNKNOWN"
		}
		if j.count == 0 {
			return "STOPPED"
		}
		return "RUNNING"
	}
}

func main() {
	in := bufio.NewScanner(os.Stdin)
	for in.Scan() {
		fmt.Println(handle(strings.Fields(in.Text())))
	}
}
