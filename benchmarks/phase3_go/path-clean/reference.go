package main
import("bufio";"fmt";"os";"strings";"strconv";"sort")
var _=strings.Split;var _=strconv.Itoa;var _=sort.Ints
func main(){s:=bufio.NewScanner(os.Stdin);s.Buffer(make([]byte,4096),1048576);w:=bufio.NewWriter(os.Stdout);defer w.Flush();for s.Scan(){line:=s.Text();parts:=[]string{};for _,x:=range strings.Split(line,"/"){switch x{case "",".":case "..":if len(parts)>0{parts=parts[:len(parts)-1]};default:parts=append(parts,x)}};fmt.Fprintln(w,"/"+strings.Join(parts,"/"))}}
