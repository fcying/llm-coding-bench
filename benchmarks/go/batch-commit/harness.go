package main

import (
	"bufio"
	"fmt"
	"os"
)

type call struct {
	now, ready, expires int
	priority            [3]int
	ack, lag            int
}

type fault int

const (
	correct fault = iota
	lateStart
	lateExpiry
	appendRetry
	compactAck
	extraAttempt
	capBeforePriority
)

// Build a batch, apply its result, then poll the queue once.
func (c call) next(bug fault) int {
	var batch [2]int
	var selected [3]bool
	for slot := range batch {
		best, seen := -1, 0
		for i, p := range c.priority {
			if selected[i] {
				continue
			}
			if i == 0 && (c.ready > c.now || (bug == lateStart && c.ready == c.now) || c.now >= c.expires) {
				continue
			}
			seen++
			if bug == capBeforePriority && seen > len(batch)-slot {
				break
			}
			if best < 0 || p > c.priority[best] {
				best = i
			}
		}
		batch[slot] = best
		selected[best] = true
	}

	end := c.now + 1
	ready := [3]int{c.ready, c.now, c.now}
	var retired [3]bool
	left := c.ack
	for _, i := range batch {
		if bug == compactAck && i == 0 && c.expires <= end {
			retired[i] = true
			continue
		}
		switch {
		case left > 0:
			retired[i] = true
			left--
		case i == 0 && bug != extraAttempt:
			retired[i] = true
		default:
			ready[i] = end + 1
		}
	}

	at := end + c.lag
	best := -1
	for i, p := range c.priority {
		if retired[i] || ready[i] > at {
			continue
		}
		if i == 0 && (at > c.expires || (at == c.expires && bug != lateExpiry)) {
			continue
		}
		if best < 0 || p > c.priority[best] ||
			(bug == appendRetry && p == c.priority[best] && selected[best] && !selected[i]) {
			best = i
		}
	}
	return best + 1
}

// Independent oracle: compute each job's rank at dispatch by counting
// predecessors. Score only jobs that can still run at the observation time.
func (c call) byRank() int {
	var score [3]int
	for i, p := range c.priority {
		score[i] = 3*p + (3 - i)
	}
	available := [3]bool{c.ready <= c.now && c.now < c.expires, true, true}
	poll := c.now + c.lag + 1
	id, high := 0, 0
	for i, s := range score {
		if i == 0 && (poll < c.ready || poll >= c.expires) {
			continue
		}
		if available[i] {
			rank := 0
			for j, other := range score {
				if available[j] && other > s {
					rank++
				}
			}
			if rank < 2 && (rank < c.ack || i == 0 || c.lag == 0) {
				continue
			}
		}
		if s > high {
			id, high = i+1, s
		}
	}
	return id
}

func main() {
	in := bufio.NewReader(os.Stdin)
	out := bufio.NewWriter(os.Stdout)
	defer out.Flush()
	for {
		var c call
		p := &c.priority
		if _, err := fmt.Fscan(in, &c.now, &c.ready, &c.expires, &p[0], &p[1], &p[2], &c.ack, &c.lag); err != nil {
			return
		}
		fmt.Fprintln(out, c.next(correct), c.byRank(), c.next(lateStart), c.next(lateExpiry),
			c.next(appendRetry), c.next(compactAck), c.next(extraAttempt), c.next(capBeforePriority))
	}
}
