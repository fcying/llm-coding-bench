package main

import (
	"bufio"
	"encoding/hex"
	"fmt"
	"os"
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
	Push([]byte) [][]byte
	Reset()
}

type decoder struct {
	profile Profile
	pending []byte
}

func NewFramer(p Profile) Framer {
	return &decoder{profile: p}
}

func (d *decoder) Reset() {
	d.pending = nil
}

func (d *decoder) Push(chunk []byte) [][]byte {
	if !d.profile.Packet {
		return [][]byte{chunk}
	}
	d.pending = append(d.pending, chunk...)
	var frames [][]byte
	for len(d.pending) >= 3 {
		b := d.pending
		n := int(b[2])
		if b[0] != 0xA5 || b[1] != 0x5A || n > d.profile.Max {
			d.pending = b[1:]
			continue
		}
		if len(b) < n+4 {
			break
		}
		sum := b[2]
		for _, v := range b[3 : n+3] {
			sum ^= v
		}
		if sum != b[n+3] {
			d.pending = b[1:]
			continue
		}
		frames = append(frames, b[3:n+3])
		d.pending = b[n+4:]
	}
	return frames
}

func main() {
	ports := make(map[string]Framer)
	s := bufio.NewScanner(os.Stdin)
	for s.Scan() {
		fields := strings.Fields(s.Text())
		id, data := fields[0], fields[1]
		if ports[id] == nil {
			ports[id] = NewFramer(profiles[id])
		}
		if data == "-" {
			ports[id].Reset()
			continue
		}
		chunk, _ := hex.DecodeString(data)
		for _, payload := range ports[id].Push(chunk) {
			fmt.Printf("%s:%X\n", id, payload)
		}
	}
}
