package main
import("bufio";"fmt";"os";"strings";"strconv";"sort")
var _=strings.Split;var _=strconv.Itoa;var _=sort.Ints
func main(){s:=bufio.NewScanner(os.Stdin);s.Buffer(make([]byte,4096),1048576);w:=bufio.NewWriter(os.Stdout);defer w.Flush();for s.Scan(){line:=s.Text();last:=map[byte]int{};start,best:=0,0;for i:=0;i<len(line);i++{if j,ok:=last[line[i]];ok&&j>=start{start=j+1};last[line[i]]=i;if i-start+1>best{best=i-start+1}};fmt.Fprintln(w,best)}}
