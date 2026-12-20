package main

import (
	"bufio"
	"encoding/hex"
	"fmt"
	"os"
	"strconv"
	"strings"
)

type Profile struct {
	Packet bool
	Max    int
}

var profiles = map[string]Profile{
	"console": {},
	"meter":   {Packet: true, Max: 3},
	"probe":   {Packet: true, Max: 8},
}

type Framer interface {
	Push([]byte)
	Poll() ([]byte, bool)
	Resolve(bool)
}

type decoder struct {
	profile Profile
	streams [][]byte // only the last is open
}

func NewFramer(p Profile) Framer {
	return &decoder{profile: p, streams: [][]byte{nil}}
}

func (d *decoder) Push(chunk []byte) {
	if chunk == nil {
		d.streams = append(d.streams, nil)
		return
	}
	i := len(d.streams) - 1
	d.streams[i] = append(d.streams[i], chunk...)
}

func (d *decoder) Resolve(accept bool) {
	b := d.streams[0]
	if accept {
		d.streams[0] = b[int(b[2])+4:]
	} else {
		d.streams[0] = b[1:]
	}
}

func (d *decoder) Poll() ([]byte, bool) {
	for {
		b := d.streams[0]
		if len(b) == 0 {
			if len(d.streams) == 1 {
				return nil, false
			}
			d.streams = d.streams[1:]
			continue
		}
		if !d.profile.Packet {
			d.streams[0] = nil
			return b, true
		}
		if len(b) >= 3 && b[0] == 0xA5 && b[1] == 0x5A && int(b[2]) <= d.profile.Max {
			n := int(b[2])
			if len(b) < n+4 {
				if len(d.streams) == 1 {
					return nil, false
				}
			} else {
				sum := b[2]
				for _, v := range b[3 : n+3] {
					sum ^= v
				}
				if sum == b[n+3] {
					return b[3 : n+3], true
				}
			}
		} else if len(b) < 3 && len(d.streams) == 1 {
			return nil, false
		}
		d.streams[0] = b[1:]
	}
}

type Port struct {
	Framer
	pending int
}

func main() {
	ports := map[string]*Port{}
	var scratch [48]byte
	next := 0
	s := bufio.NewScanner(os.Stdin)
	for s.Scan() {
		f := strings.Fields(s.Text())
		id, op := f[0], f[1]
		cfg := profiles[id]
		p := ports[id]
		if p == nil {
			p = &Port{NewFramer(cfg), 0}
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
		if cfg.Packet {
			next++
			p.pending = next
		}
		fmt.Printf("%s:%d:%X\n", id, p.pending, data)
	}
}
