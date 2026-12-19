package main
import("bufio";"fmt";"os";"strings";"strconv";"sort")
var _=strings.Split;var _=strconv.Itoa;var _=sort.Ints
func main(){s:=bufio.NewScanner(os.Stdin);s.Buffer(make([]byte,4096),1048576);w:=bufio.NewWriter(os.Stdout);defer w.Flush();for s.Scan(){line:=s.Text();p:=strings.Split(line,",");x,_:=strconv.Atoi(p[0]);a,_:=strconv.Atoi(p[1]);b,_:=strconv.Atoi(p[2]);if x>=a&&x<=b{fmt.Fprintln(w,"YES")}else{fmt.Fprintln(w,"NO")}}}
