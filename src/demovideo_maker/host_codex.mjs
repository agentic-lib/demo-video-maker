// Narrow adapter for the tested Codex desktop app-tools protocol, not a generic host gateway.
import net from 'node:net';
process.stdin.setEncoding('utf8');
let text='';
for await(const chunk of process.stdin)text+=chunk;
const input=JSON.parse(text), context=input.context;
let socket,buffer=Buffer.alloc(0),nextId=0,deliveryStarted=false;
const pending=new Map();
function failAll(error){for(const p of pending.values())p.reject(error);pending.clear();}
function request(method,params){
  const id=++nextId,payload=Buffer.from(JSON.stringify({jsonrpc:'2.0',id,method,params}));
  if(payload.length>8*1024*1024)throw Error('Request too large.');
  const frame=Buffer.alloc(4+payload.length);frame.writeUInt32LE(payload.length);payload.copy(frame,4);
  const promise=new Promise((resolve,reject)=>pending.set(id,{resolve,reject}));
  if(method==='tools/call')deliveryStarted=true;
  socket.write(frame);return promise;
}
try{
  if(!context?.pipe||!context?.caller_thread||!context?.target_thread)throw Error('Missing host context.');
  socket=net.createConnection(context.pipe);
  socket.setTimeout(10000);
  socket.on('timeout',()=>socket.destroy(Error('Host timeout.')));
  socket.on('error',failAll);
  socket.on('close',()=>failAll(Error('Host closed connection.')));
  socket.on('data',chunk=>{
    buffer=Buffer.concat([buffer,chunk]);
    while(buffer.length>=4){
      const length=buffer.readUInt32LE(0);
      if(length>8*1024*1024){socket.destroy(Error('Host frame too large.'));return;}
      if(buffer.length<length+4)return;
      let response;
      try{response=JSON.parse(buffer.subarray(4,4+length).toString('utf8'));}catch{socket.destroy(Error('Invalid host response.'));return;}
      buffer=buffer.subarray(4+length);
      const p=pending.get(response.id);
      if(p){pending.delete(response.id);if(response.error){const error=Error('Host rejected the request.');error.explicitRejection=true;p.reject(error);}else p.resolve(response.result);}
    }
  });
  await new Promise((resolve,reject)=>{socket.once('connect',resolve);socket.once('error',reject);});
  const catalog=await request('tools/list',{threadStartKind:'all'});
  const toolName=input.operation==='open'?'open_in_codex':'send_message_to_thread';
  const tool=catalog.tools?.find(t=>t.name===toolName&&t.namespace==='codex_app');
  if(!tool||!tool.inputSchema?.properties?.threadId)throw Error('Unsupported host tool schema.');
  if(input.operation!=='open'&&!tool.inputSchema?.properties?.prompt)throw Error('Unsupported message schema.');
  if(input.operation==='open'){
    const url=new URL(input.message);
    if(url.protocol!=='http:'||url.hostname!=='127.0.0.1'||!url.port||!url.pathname.startsWith('/projects/p_'))throw Error('Invalid local review URL.');
  }
  if(input.operation==='probe')console.log(JSON.stringify({state:'ready'}));
  else{
    if(!['send','open'].includes(input.operation)||!input.request_id||!input.message)throw Error('Unsupported bridge operation.');
    const result=await request('tools/call',{
      namespace:tool.namespace,tool:tool.name,callerSource:'codex',hostId:context.host_id,
      threadId:context.caller_thread,callId:input.request_id,turnId:'dvm-'+input.request_id,
      arguments:input.operation==='open'
        ?{threadId:context.target_thread,target:{type:'browser',url:input.message},placement:'right'}
        :{threadId:context.target_thread,hostId:context.host_id,prompt:input.message}
    });
    console.log(JSON.stringify(result?.success===true?{state:'sent'}:{state:'failed',error:'The host did not accept the continuation request.'}));
  }
}catch(error){
  const state=deliveryStarted&&!error.explicitRejection?'unknown':'failed';
  console.log(JSON.stringify({state,error:state==='unknown'?'Delivery is uncertain; check the target conversation before manually continuing.':'Cannot reach a compatible Codex host. Reopen the workbench from that conversation.'}));
}finally{socket?.destroy();}
