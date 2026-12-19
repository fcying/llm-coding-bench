package main
import("bufio";"fmt";"os";"strings";"strconv";"sort")
var _=strings.Split;var _=strconv.Itoa;var _=sort.Ints
func main(){s:=bufio.NewScanner(os.Stdin);s.Buffer(make([]byte,4096),1048576);w:=bufio.NewWriter(os.Stdout);defer w.Flush();for s.Scan(){line:=s.Text();if line==""{fmt.Fprintln(w);continue};type I struct{a,b int};var v []I;for _,x:=range strings.Split(line,";"){p:=strings.Split(x,",");a,_:=strconv.Atoi(p[0]);b,_:=strconv.Atoi(p[1]);v=append(v,I{a,b})};sort.Slice(v,func(i,j int)bool{return v[i].a<v[j].a});r:=[]I{v[0]};for _,x:=range v[1:]{j:=len(r)-1;if x.a<=r[j].b{if x.b>r[j].b{r[j].b=x.b}}else{r=append(r,x)}};out:=[]string{};for _,x:=range r{out=append(out,fmt.Sprintf("%d,%d",x.a,x.b))};fmt.Fprintln(w,strings.Join(out,";"))}}
