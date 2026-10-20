import { useEffect, useState } from 'react'
import type { Credential } from '@/types'
import * as api from '@/services/api'
import { useUIStore } from '@/stores/uiStore'
import '@/styles/interactions.css'

const empty = {name:'',username:'',password:'',url:'',notes:''}

export default function CredentialSettings() {
  const [items,setItems] = useState<Credential[]>([])
  const [draft,setDraft] = useState({...empty,credential_id:''})
  const [visible,setVisible] = useState<Record<string,string>>({})
  const [error,setError] = useState('')
  const [busy,setBusy] = useState(false)
  const refresh = () => api.listCredentials().then(result=>setItems(result.credentials))
  useEffect(()=>{void refresh().catch(reason=>setError(String(reason)))},[])
  const edit = async(id:string) => {
    try { const value=await api.getCredential(id);setDraft({...value,password:value.password||'',credential_id:id}) }
    catch(reason){setError(String(reason))}
  }
  const reveal = async(id:string) => {
    if(visible[id]){setVisible(current=>{const next={...current};delete next[id];return next});return}
    try{const value=await api.getCredential(id);setVisible(current=>({...current,[id]:value.password||''}))}
    catch(reason){setError(String(reason))}
  }
  return <section><h3>密码</h3><p>模型可以通过密码工具读取并使用这里保存的账号和密码。</p>
    {error&&<p role="alert">{error}</p>}
    {items.map(item=><div className="credential-row" key={item.id}><div><strong>{item.name}</strong><div>{item.username} {item.url}</div>{visible[item.id]&&<code>{visible[item.id]}</code>}</div>
      <button onClick={()=>void reveal(item.id)}>{visible[item.id]?'隐藏':'查看'}</button><button onClick={()=>void edit(item.id)}>编辑</button>
      <button onClick={()=>useUIStore.getState().showConfirm({message:`删除密码“${item.name}”？`,danger:true,onConfirm:()=>{void api.deleteCredential(item.id).then(()=>{setVisible({});return refresh()}).catch(reason=>setError(String(reason)))}})}>删除</button></div>)}
    <form className="interaction-form" onSubmit={event=>{event.preventDefault();setBusy(true);setError('');void api.saveCredential(draft).then(()=>{setDraft({...empty,credential_id:''});return refresh()}).catch(reason=>setError(String(reason))).finally(()=>setBusy(false))}}>
      <strong>{draft.credential_id?'编辑密码':'新增密码'}</strong>
      {(['name','username','password','url','notes'] as const).map(key=><label key={key}><span>{{name:'名称',username:'账号',password:'密码',url:'网站',notes:'备注'}[key]}</span><input required={key==='name'||key==='password'} type={key==='password'?'password':'text'} value={draft[key]} onChange={event=>setDraft({...draft,[key]:event.target.value})}/></label>)}
      <div className="interaction-form__actions"><button disabled={busy}>保存</button>{draft.credential_id&&<button type="button" onClick={()=>setDraft({...empty,credential_id:''})}>取消编辑</button>}</div>
    </form>
  </section>
}
