// Offline smoke test for the optional Codex Gmail transport. Run with Node.
const fs = require("node:fs")
const path = require("node:path")
const assert = require("node:assert/strict")
const vm = require("node:vm")
const source = fs.readFileSync(path.join(__dirname,"../references/gmail-connector.js"), "utf8")
const connector = vm.runInNewContext(source)
const html = '<h3><a href="https://example.org/1" class="gse_alrt_title">One</a></h3>' +
  "<h3><a class='other gse_alrt_title' href='https://example.org/2'>Two</a></h3>" +
  "<div style='color: #006621'>Source</div><div class='gse_alrt_sni'>Context</div>"
let rows, command, cleaned
const tools = {
  exec_command: async ({cmd}) => {
    let output=""
    if(cmd==="date +%s") output="1700000000"
    if(cmd.startsWith("mktemp")) output="/tmp/temporary"
    if(cmd.startsWith("umask")) rows=cmd.split("\n").slice(1,-1).map(JSON.parse)
    if(cmd.startsWith("cd ")) command=cmd
    if(cmd.startsWith("rm -f ")) cleaned=true
    return {exit_code:0,output}
  },
  mcp__codex_apps__gmail_search_email_ids:async ({next_page_token}) => ({
    structuredContent: next_page_token ? {message_ids:["b"]} : {message_ids:["a"],next_page_token:"next"}
  }),
  mcp__codex_apps__gmail_batch_read_email:async ({message_ids}) => ({
    structuredContent:{responses:message_ids.map(id=>({id,internal_date:"1699999999000",
      payload:{mime_type:"text/html",body:{content:html}}}))}
  })
}
async function test() {
  await connector({tools, project:"/example",run:"weekly-20260101"})
  assert.equal(rows[0].pages,2)
  assert.equal(rows[1].titles,2)
  assert.deepEqual(rows[1].entries,[["https://example.org/1","One","",""],["https://example.org/2","Two","Source","Context"]])
  assert.match(command, /-m scholar_alert_reader.research_brief/)
  assert.ok(cleaned)
}
test().catch(e=>{console.error(e);process.exitCode=1})
