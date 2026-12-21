package main

import (
	"bufio"
	"encoding/hex"
	"fmt"
	"os"
	"strconv"
	"strings"
)

var limits = map[string]int{"console": 0, "meter": 3, "probe": 8}

type port struct {
	max, pending int
	streams      [][]byte
	base, offer  []byte
}

func (p *port) Push(b []byte) {
	if b == nil || len(p.streams) == 0 {
		p.streams = append(p.streams, nil)
	}
	i := len(p.streams) - 1
	p.streams[i] = append(p.streams[i], b...)
}

func (p *port) Resolve(yes bool) {
	n := 1
	if yes {
		n = len(p.offer) + 4
		p.base = p.offer
	}
	p.streams[0] = p.streams[0][n:]
}

// Incomplete frames return a positive size larger than len(b).
func (p *port) candidate(b []byte) (int, []byte) {
	if len(b) < 3 {
		return 3, nil
	}
	n := int(b[2] & 127)
	delta := b[2] >= 128
	if b[0] != 0xa5 || b[1] != 0x5a || n > p.max || delta && (n == 0 || len(p.base) != n) {
		return 0, nil
	}
	if len(b) < n+4 {
		return n + 4, nil
	}
	data := b[3 : n+3]
	if delta {
		data = append([]byte(nil), data...)
		for i := range data {
			data[i] ^= p.base[i]
		}
	}
	check := b[2]
	for _, v := range data {
		check ^= v
	}
	if check != b[n+3] {
		return n + 4, nil
	}
	return n + 4, data
}

func (p *port) Poll() ([]byte, bool) {
	for len(p.streams) > 0 {
		b := p.streams[0]
		if p.max == 0 {
			p.streams = nil
			return b, len(b) > 0
		}
		if len(b) == 0 && len(p.streams) > 1 {
			p.streams = p.streams[1:]
			p.base = nil
			continue
		}
		size, data := p.candidate(b)
		if data != nil {
			p.offer = data
			return data, true
		}
		if size > len(b) && len(p.streams) == 1 {
			break
		}
		p.streams[0] = b[1:]
	}
	return nil, false
}

func main() {
	ports := map[string]*port{}
	var scratch [48]byte
	next := 0
	s := bufio.NewScanner(os.Stdin)
	for s.Scan() {
		f := strings.Fields(s.Text())
		id, op := f[0], f[1]
		limit := limits[id]
		p := ports[id]
		if p == nil {
			p = &port{max: limit}
			ports[id] = p
		}
		switch op {
		case "-":
			p.Push(nil)
		case "YES", "NO":
			n, _ := strconv.Atoi(f[2])
			if n != p.pending {
				continue
			}
			p.pending = 0
			p.Resolve(op == "YES")
		default:
			n, _ := hex.Decode(scratch[:], []byte(op))
			p.Push(scratch[:n])
		}
		if p.pending != 0 {
			continue
		}
		data, ok := p.Poll()
		if !ok {
			continue
		}
		if limit != 0 {
			next++
			p.pending = next
		}
		fmt.Printf("%s:%d:%X\n", id, p.pending, data)
	}
}
