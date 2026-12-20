package main

import (
	"bufio"
	"context"
	"fmt"
	"os"
	"strings"
)

type fetch struct {
	id, key string
	ctx     context.Context
	cancel  context.CancelFunc
	waiting map[string]chan string
}

type subscription struct {
	job   *fetch
	box   chan string
	moved bool
}

type service struct {
	current map[string]*fetch
	jobs    map[string]*fetch
	subs    map[string]subscription
}

func (s *service) stop(j *fetch) {
	j.cancel()
	if s.current[j.key] == j {
		delete(s.current, j.key)
	}
}

func (s *service) handle(f []string) string {
	id := f[1]
	sub, known := s.subs[id]
	switch f[0] {
	case "SUB":
		if known {
			return "DUP"
		}
		key := f[2]
		j := s.current[key]
		status := "JOIN "
		if j == nil {
			ctx, cancel := context.WithCancel(context.Background())
			j = &fetch{id, key, ctx, cancel, make(map[string]chan string)}
			s.current[key], s.jobs[id] = j, j
			status = "START "
		}
		box := make(chan string, 1)
		j.waiting[id] = box
		s.subs[id] = subscription{job: j, box: box}
		return status + j.id
	case "FORGET":
		if s.current[id] == nil {
			return "MISS"
		}
		delete(s.current, id)
		return "DETACHED"
	case "CANCEL":
		if !known || sub.job.waiting[id] == nil {
			return "MISS"
		}
		delete(sub.job.waiting, id)
		close(sub.box)
		if len(sub.job.waiting) == 0 {
			s.stop(sub.job)
		}
		return "CANCELED"
	case "FINISH", "RETRY":
		j := s.jobs[id]
		if j == nil || j.ctx.Err() != nil {
			return "STALE"
		}
		target := s.current[j.key]
		for name, box := range j.waiting {
			delete(j.waiting, name)
			w := s.subs[name]
			if f[0] == "RETRY" && target != nil && target != j && !w.moved {
				w.job, w.moved = target, true
				s.subs[name] = w
				target.waiting[name] = box
				continue
			}
			if f[0] == "RETRY" {
				box <- "ERROR"
			} else {
				box <- f[2]
			}
			close(box)
		}
		s.stop(j)
		return "SENT"
	case "READ":
		if !known {
			return "UNKNOWN"
		}
		select {
		case value, ok := <-sub.box:
			if !ok {
				return "CLOSED"
			}
			return value
		default:
			return "WAIT"
		}
	default: // CHECK
		j := s.jobs[id]
		if j == nil {
			return "UNKNOWN"
		}
		if j.ctx.Err() != nil {
			return "STOPPED"
		}
		return "RUNNING"
	}
}

func main() {
	s := service{make(map[string]*fetch), make(map[string]*fetch), make(map[string]subscription)}
	in := bufio.NewScanner(os.Stdin)
	for in.Scan() {
		fmt.Println(s.handle(strings.Fields(in.Text())))
	}
}
