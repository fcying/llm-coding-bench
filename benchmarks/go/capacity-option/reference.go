package main

import (
	"bufio"
	"fmt"
	"math/big"
	"os"
	"regexp"
)

var capacity = regexp.MustCompile(`^([0-9]+)(\.([0-9]{1,3}))?([KMG]i?B|B)?$`)
var factors = map[string]int64{
	"": 1, "B": 1,
	"KB": 1000, "MB": 1000000, "GB": 1000000000,
	"KiB": 1 << 10, "MiB": 1 << 20, "GiB": 1 << 30,
}

func parse(line string) string {
	if line == "unlimited" {
		return "LIMIT=unlimited"
	}
	m := capacity.FindStringSubmatch(line)
	if m == nil || (m[2] != "" && m[4] == "") {
		return "ERR syntax"
	}
	unit := m[4]
	// Scale in thousandths before division so no precision is lost.
	fraction := (m[3] + "000")[:3]
	n, _ := new(big.Int).SetString(m[1]+fraction, 10)
	if unit == "" && n.Sign() == 0 {
		return "LIMIT=unlimited"
	}
	n.Mul(n, big.NewInt(factors[unit]))
	var remainder big.Int
	n.QuoRem(n, big.NewInt(1000), &remainder)
	if remainder.Sign() != 0 {
		return "ERR precision"
	}
	if n.Sign() == 0 || n.BitLen() > 32 {
		return "ERR range"
	}
	return "LIMIT=" + n.String()
}

func main() {
	s := bufio.NewScanner(os.Stdin)
	for s.Scan() {
		fmt.Println(parse(s.Text()))
	}
}
