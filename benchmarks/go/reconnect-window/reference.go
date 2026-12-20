package main

import (
	"bufio"
	"fmt"
	"os"
	"strconv"
	"strings"
)

type command struct {
	id, op   string
	seq      int
	canceled bool
}

type link struct {
	gen, next int
	ready     bool
	jobs      []command
}

func num(s string) int {
	n, _ := strconv.Atoi(s)
	return n
}

func (l *link) disconnect() {
	kept := l.jobs[:0]
	for _, c := range l.jobs {
		if c.canceled {
			continue
		}
		if c.op == "W" && c.seq != 0 {
			fmt.Println("UNKNOWN", c.id)
			continue
		}
		c.seq = 0
		kept = append(kept, c)
	}
	*l = link{jobs: kept}
}

func (l *link) step(f []string) {
	switch f[0] {
	case "ADD":
		l.jobs = append(l.jobs, command{id: f[1], op: f[2]})
	case "CANCEL":
		for i, c := range l.jobs {
			if c.id != f[1] || c.canceled {
				continue
			}
			fmt.Println("CANCELED", c.id)
			if c.seq == 0 {
				l.jobs = append(l.jobs[:i], l.jobs[i+1:]...)
			} else {
				l.jobs[i].canceled = true
			}
			break
		}
	case "OPEN":
		l.gen = num(f[1])
		fmt.Println("HELLO", l.gen)
	case "READY":
		if num(f[1]) == l.gen {
			l.ready = true
		}
	case "DOWN":
		if num(f[1]) == l.gen {
			l.disconnect()
		}
	case "ACK", "TIMEOUT":
		if num(f[1]) != l.gen {
			return
		}
		seq := num(f[2])
		for i, c := range l.jobs {
			if c.seq != seq {
				continue
			}
			if f[0] == "TIMEOUT" {
				l.disconnect()
			} else {
				if !c.canceled {
					fmt.Println("DONE", c.id)
				}
				l.jobs = append(l.jobs[:i], l.jobs[i+1:]...)
			}
			break
		}
	}
	if !l.ready {
		return
	}
	for i := 0; i < len(l.jobs) && i < 2; i++ {
		c := &l.jobs[i]
		if c.seq == 0 {
			l.next++
			c.seq = l.next
			fmt.Println("TX", l.gen, c.seq, c.id, c.op)
		}
	}
}

func main() {
	var l link
	s := bufio.NewScanner(os.Stdin)
	for s.Scan() {
		l.step(strings.Fields(s.Text()))
	}
}
