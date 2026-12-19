package main
import("bufio";"fmt";"os";"strings";"strconv";"sort")
var _=strings.Split;var _=strconv.Itoa;var _=sort.Ints
func main(){s:=bufio.NewScanner(os.Stdin);s.Buffer(make([]byte,4096),1048576);w:=bufio.NewWriter(os.Stdout);defer w.Flush();for s.Scan(){line:=s.Text();m:=map[string]int{};for _,x:=range strings.Fields(line){p:=strings.Split(x,"=");v,_:=strconv.Atoi(p[1]);m[p[0]]+=v};keys:=[]string{};for k,v:=range m{if v!=0{keys=append(keys,k)}};sort.Strings(keys);out:=[]string{};for _,k:=range keys{out=append(out,fmt.Sprintf("%s:%d",k,m[k]))};if len(out)==0{fmt.Fprintln(w,"-")}else{fmt.Fprintln(w,strings.Join(out,","))}}}
