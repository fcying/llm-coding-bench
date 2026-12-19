package main
import("bufio";"fmt";"os";"strings";"strconv";"sort")
var _=strings.Split;var _=strconv.Itoa;var _=sort.Ints
func main(){s:=bufio.NewScanner(os.Stdin);s.Buffer(make([]byte,4096),1048576);w:=bufio.NewWriter(os.Stdout);defer w.Flush();for s.Scan(){line:=s.Text();m:=map[string]int{};bad:=0;for _,x:=range strings.Fields(line){p:=strings.Split(x[1:],":");k:=p[0];n,_:=strconv.Atoi(p[1]);v:=m[k];if x[0]=='+'{v+=n}else if v>=n{v-=n}else{bad++};m[k]=v};keys:=[]string{};for k:=range m{keys=append(keys,k)};sort.Strings(keys);out:=[]string{};for _,k:=range keys{out=append(out,fmt.Sprintf("%s:%d",k,m[k]))};fmt.Fprintf(w,"%d|%s\n",bad,strings.Join(out,","))}}
