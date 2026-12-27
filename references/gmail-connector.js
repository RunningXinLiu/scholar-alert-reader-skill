// Read-only Gmail fallback for the Codex functions.exec runtime.
// No mail headers, credentials or raw messages are saved to a project.
// Use an absolute project directory. Optionally pass the Python executable
// and the source checkout directory when the package isn't installed.
async ({tools, project, run, python="python3", checkout}) => {
  const call = async cmd => {
    let r=await tools.exec_command({cmd,yield_time_ms:20000})
    while(r.session_id)r=await tools.write_stdin({session_id:r.session_id,chars:"",yield_time_ms:20000})
    if(r.exit_code)throw Error("Local connector import failed. Check project and retrieval.")
    return r.output.trim()
  }
  const quote = x => "'"+x.replaceAll("'","'\\''")+"'"
  if(!/^weekly-[0-9_-]+$/.test(run)) throw Error("Use a dated weekly run name")
  const end=Number(await call("date +%s")), start=end-14*86400
  const query="from:scholaralerts-noreply@google.com after:"+start+" before:"+end
  let token, pages=0
  const ids=[], pagesSeen=new Set()
  do {
    const res=await tools.mcp__codex_apps__gmail_search_email_ids({query,max_results:100,next_page_token:token})
    if(!res.structuredContent) throw Error("Gmail search incomplete after "+pages+" pages")
    ids.push(...res.structuredContent.message_ids)
    pages++;token=res.structuredContent.next_page_token
    if(token && pagesSeen.has(token)) throw Error("Repeated Gmail page")
    pagesSeen.add(token)
  }while(token)
  if(new Set(ids).size!==ids.length) throw Error("Duplicate Gmail IDs")
  function decode(message) {
    function parts(p) {return [p,...(p.parts||[]).flatMap(parts)]}
    const html=parts(message.payload).find(p=>p.mime_type==="text/html" && p.body?.content)?.body.content||""
    const anchors=[...html.matchAll(/<a\b(?=[^>]*\bclass\s*=\s*["'][^"']*\bgse_alrt_title\b[^"']*["'])[^>]*>/gi)]
    if(!anchors.length) throw Error("No Scholar title found")
    const entries=anchors.map((anchor,i)=>{
      const href=anchor[0].match(/\bhref\s*=\s*(["'])(.*?)\1/is)
      const block=html.slice(anchor.index+anchor[0].length, anchors[i+1]?.index)
      const title=block.match(/^((?:(?!<a\b).)*?)<\/a>\s*(?:<\/h3>\s*)?/is)
      if(!href || !title) throw Error("Unparsed Scholar title")
      const rest=block.slice(title[0].length)
      const source=rest.match(/^<div\b[^>]*color:\s*#006621[^>]*>(.*?)<\/div>\s*/is)
      const snippet=rest.slice(source?.[0].length||0).match(/^<div\b[^>]*\bclass\s*=\s*["'][^"']*\bgse_alrt_sni\b[^"']*["'][^>]*>(.*?)<\/div>/is)
      return [href[2],title[1],source?.[1]||"",snippet?.[1]||""]
    })
    return {id:message.id,ts:Number(message.internal_date),titles:anchors.length,entries}
  }
  const rows=[], failed=[]
  async function read(batch){
    let ms
    try{
      ms=(await tools.mcp__codex_apps__gmail_batch_read_email({message_ids:batch})).structuredContent?.responses
    }catch{}
    if(!ms || ms.length!==batch.length){
      if(batch.length===1){failed.push(batch[0]);return}
      const n=batch.length>>1;await read(batch.slice(0,n));await read(batch.slice(n));return
    }
    for(const [i,m] of ms.entries()){
      try{
        if(m.id!==batch[i]) throw Error("Mismatched ID")
        rows.push(decode(m))
      }catch{failed.push(batch[i])}
    }
  }
  for(let i=0;i<ids.length;i+=40)await read(ids.slice(i,i+40))
  if(failed.length)throw Error("Incomplete Gmail read or parse: matched="+ids.length+" parsed="+rows.length+" failed="+failed.length)
  const temp=quote(await call('mktemp "${TMPDIR:-/tmp}/alert.XXXXXXXX"'))
  async function append(lines){
    if(lines.includes("\nEND_READER_ROWS\n")) throw Error("Unexpected input")
    await call("umask 077; cat >> "+temp+" <<'END_READER_ROWS'\n"+lines+"END_READER_ROWS")
  }
  try{
    let chunk=JSON.stringify({ids,query,start,end,pages,complete:true})+"\n"
    for(const row of rows){
      const line=JSON.stringify(row)+"\n"
      if(chunk.length+line.length>60000){await append(chunk);chunk=""}
      chunk+=line
    }
    await append(chunk)
    const moduleCmd = quote(python)+" -m scholar_alert_reader.research_brief --project "+
        quote(project)+" connector "+quote(run)+" < "+temp
    const wrapper = "./research_brief.sh connector "+quote(run)+" < "+temp
    return await call("cd "+quote(project)+" && if [ -x ./research_brief.sh ]; then "+
        wrapper+"; else "+(checkout ? "cd "+quote(checkout)+" && " : "")+moduleCmd+"; fi")
  } finally {await call("rm -f "+temp)}
}
