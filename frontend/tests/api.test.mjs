import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createApi,uploadPdf,validatePdf,ApiError} from '../src/api.js';

test('authentication is required before making any API request',async()=>{
  let called=false;const api=createApi('https://api.example.test/Prod',async()=>null,async()=>{called=true;});
  await assert.rejects(api('/documents'),error=>error instanceof ApiError&&error.status===401);assert.equal(called,false);
});
test('tokens only go to the configured API and data uses JSON body',async()=>{
  let request;const api=createApi('https://api.example.test/Prod/',async()=>'secret',async(url,options)=>{request={url,options};return{ok:true,status:200,json:async()=>({answer:'ok'})};});
  await api('/ask',{method:'POST',body:{question:'private'}});
  assert.equal(request.url,'https://api.example.test/Prod/ask');assert.equal(request.options.headers.Authorization,'Bearer secret');assert.equal(JSON.parse(request.options.body).question,'private');assert.equal(request.options.redirect,'error');
  await assert.rejects(api('//evil.example/test'));assert.throws(()=>createApi('http://public.example',async()=>'x'));
});
test('API errors preserve status and do not turn into successful results',async()=>{
  for(const status of [400,401,403,404,409,429,500,503]){
    const api=createApi('https://api.example.test',async()=>'secret',async()=>({ok:false,status,json:async()=>({message:'failed'})}));
    await assert.rejects(api('/ask'),error=>error.status===status&&error.message==='failed');
  }
});
test('malformed backend responses are rejected',async()=>{
  const api=createApi('https://api.example.test',async()=>'secret',async()=>({ok:true,status:200,json:async()=>{throw new Error('bad json');}}));
  await assert.rejects(api('/documents'),error=>error instanceof ApiError);
});
test('PDF constraints are enforced before obtaining an upload session',()=>{
  for(const file of [null,{name:'a.txt',size:3},{name:'a.pdf',size:0},{name:'a.pdf',size:10*1024*1024+1}])assert.throws(()=>validatePdf(file));
  validatePdf({name:'valid.PDF',size:10*1024*1024});
});
test('presigned multipart upload has no Cognito token and uses server-provided key',async()=>{
  const calls=[];let s3;const api=async(path,options)=>{calls.push({path,options});return path.includes('upload-session')?{doc_id:'doc-1',s3_key:'uploads/doc-1/document',upload_url:'https://bucket.s3.amazonaws.com',upload_fields:{key:'uploads/doc-1/document',policy:'signed-policy','Content-Type':'application/pdf'}}:{doc_id:'doc-1',status:'pending'};};
  const file=new File(['%PDF-1.4'],'test.pdf',{type:'application/pdf'});
  const id=await uploadPdf(api,file,async(url,options)=>{s3={url,options};return{ok:true,status:204};});
  assert.equal(id,'doc-1');assert.equal(s3.options.method,'POST');assert.equal(s3.options.headers,undefined);assert.equal(s3.options.body.get('policy'),'signed-policy');assert.equal(s3.options.body.get('file').name,'test.pdf');assert.equal(calls[1].options.body.s3_key,'uploads/doc-1/document');
});
test('upload follows the server-selected document and sends explicit separate-copy intent',async()=>{
  for(const keepSeparate of [false,true]){
    const expectedId=keepSeparate?'temp':'existing';
    const api=async(path,{body})=>{
      if(path.endsWith('upload-session')){
        assert.deepEqual(body,keepSeparate?{filename:'a.pdf',keep_separate:true}:{filename:'a.pdf'});
        return {doc_id:'temp',s3_key:'quarantine/temp/document',upload_url:'https://bucket.s3.amazonaws.com',upload_fields:{}};
      }
      assert.equal(body.doc_id,'temp');
      return {doc_id:expectedId,status:'pending'};
    };
    const id=await uploadPdf(api,new File(['%PDF-1.4'],'a.pdf'),async()=>({ok:true}),{keepSeparate});
    assert.equal(id,expectedId);
  }
});
test('S3 failure never submits or reports upload success',async()=>{
  const calls=[];const api=async(path)=>{calls.push(path);return{doc_id:'doc-1',s3_key:'uploads/doc-1/document',upload_url:'https://bucket.s3.amazonaws.com',upload_fields:{key:'uploads/doc-1/document'}};};
  await assert.rejects(uploadPdf(api,new File(['%PDF-1.4'],'a.pdf'),async()=>({ok:false,status:403})),/403/);assert.equal(calls.length,1);
});
test('failed submit retains a document ID for recovery rather than false completion',async()=>{
  const api=async(path)=>{if(path.includes('upload-session'))return{doc_id:'doc-1',s3_key:'uploads/doc-1/document',upload_url:'https://bucket.s3.amazonaws.com',upload_fields:{key:'uploads/doc-1/document'}};throw new ApiError(503,'unavailable');};
  await assert.rejects(uploadPdf(api,new File(['%PDF-1.4'],'a.pdf'),async()=>({ok:true,status:204})),/doc-1/);
});
test('a response from a signed-out session cannot repopulate private UI',async()=>{
  let generation=0;
  const api=createApi('https://api.example.test',async()=>'token',async()=>{generation++;return{ok:true,status:200,json:async()=>({answer:'private'})};},()=>generation);
  await assert.rejects(api('/ask'),error=>error.status===401);
});
test('logout while obtaining a token stops the request before transmission',async()=>{
  let generation=0;
  let called=false;
  const api=createApi('https://api.example.test',async()=>{generation++;return 'old-token';},async()=>{called=true;},()=>generation);
  await assert.rejects(api('/documents'),error=>error.status===401);
  assert.equal(called,false);
});

test('an old 401 cannot invalidate the current session',async()=>{
  let generation=0;
  let invalidations=0;
  const api=createApi('https://api.example.test',async()=>'old-token',async()=>{
    generation++;
    return {ok:false,status:401,json:async()=>({message:'Expired'})};
  },()=>generation,()=>invalidations++);
  await assert.rejects(api('/documents'),error=>error.status===401);
  assert.equal(invalidations,0);
});

test('an expired presigned POST must not submit, and a manual upload obtains a fresh session',async()=>{
  const calls=[];
  let sessions=0;
  const api=async(path,{body})=>{
    calls.push(path);
    if(path.endsWith('upload-session')){
      const id='doc-'+(++sessions);
      return {doc_id:id,s3_key:`quarantine/${id}/document`,upload_url:'https://storage.fixture.invalid',upload_fields:{key:id}};
    }
    assert.equal(body.doc_id,'doc-2');
    return {doc_id:body.doc_id,status:'pending'};
  };
  const file=new File(['%PDF-1.4'],'test.pdf',{type:'application/pdf'});
  await assert.rejects(uploadPdf(api,file,async()=>({ok:false,status:403})),/403/);
  assert.deepEqual(calls,['/documents/upload-session']);
  assert.equal(await uploadPdf(api,file,async()=>({ok:true,status:204})),'doc-2');
  assert.deepEqual(calls,['/documents/upload-session','/documents/upload-session','/documents/submit']);
});

test('an upload finishing after session expiration never sends submit',async()=>{
  let current=true;
  const calls=[];
  const api=async path=>{
    calls.push(path);
    return {doc_id:'doc-1',s3_key:'quarantine/doc-1/document',upload_url:'https://storage.fixture.invalid',upload_fields:{key:'doc-1'}};
  };
  const file=new File(['%PDF-1.4'],'test.pdf',{type:'application/pdf'});
  await assert.rejects(uploadPdf(api,file,async()=>{current=false;return {ok:true,status:204};},{isCurrent:()=>current}),
    error=>error.status===401);
  assert.deepEqual(calls,['/documents/upload-session']);
});
