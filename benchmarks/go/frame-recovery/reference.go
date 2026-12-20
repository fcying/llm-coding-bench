package main

import (
	"bufio"
	"fmt"
	"os"
)

type decoder struct {
	buf         []byte
	quoted, bad bool
}

func (d *decoder) feed(chunk []byte) {
	for _, b := range chunk {
		if d.quoted {
			d.quoted = false
			if b != ';' && b != '\\' {
				d.bad = true
			}
		} else if b == '\\' {
			d.quoted = true
			continue
		} else if b == ';' {
			if d.bad {
				fmt.Println("ERROR")
			} else {
				fmt.Printf("DATA:%s\n", d.buf)
			}
			d.buf = d.buf[:0]
			d.bad = false
			continue
		}
		if len(d.buf) == 8 {
			d.bad = true
		}
		if !d.bad {
			d.buf = append(d.buf, b)
		}
	}
}

func main() {
	var d decoder
	s := bufio.NewScanner(os.Stdin)
	for s.Scan() {
		d.feed(s.Bytes())
	}
	if len(d.buf) != 0 || d.quoted || d.bad {
		fmt.Println("ERROR")
	}
}
