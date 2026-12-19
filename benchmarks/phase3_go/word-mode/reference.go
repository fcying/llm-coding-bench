package main
import("bufio";"fmt";"os";"strings";"strconv";"sort")
var _=strings.Split;var _=strconv.Itoa;var _=sort.Ints
func main(){s:=bufio.NewScanner(os.Stdin);s.Buffer(make([]byte,4096),1048576);w:=bufio.NewWriter(os.Stdout);defer w.Flush();for s.Scan(){line:=s.Text();m:=map[string]int{};best:="-";n:=0;for _,x:=range strings.Fields(line){m[x]++;if m[x]>n || (m[x]==n && x<best){best=x;n=m[x]}};fmt.Fprintln(w,best)}}
