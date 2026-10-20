import { useEffect, useState } from 'react'
import type { ContentPart } from '@/types'
import ImagePreview from './ImagePreview'

export default function ContentImages({ parts }: {parts: ContentPart[]}) {
  const [images,setImages] = useState<Record<string,string>>({})
  const [selected,setSelected] = useState<ContentPart|null>(null)
  useEffect(()=>{
    let disposed=false
    void Promise.all(parts.filter(p=>p.type==='image').map(async p=>[p.path,await window.electronAPI?.readAttachmentPreview(p.path)] as const))
      .then(values=>{if(!disposed)setImages(Object.fromEntries(values.filter((entry):entry is readonly [string,string]=>!!entry[1])))})
      .catch(()=>undefined)
    return()=>{disposed=true}
  },[parts])
  return <div className="content-images">{parts.filter(p=>p.type==='image').map(part=><button key={part.path} onClick={()=>setSelected(part)} title={part.name||'查看图片'}>
    {images[part.path]?<img src={images[part.path]} alt={part.name||'图片'}/>:<span>图片不可用</span>}
  </button>)}{selected&&<ImagePreview path={selected.path} name={selected.name||'图片'} preview={images[selected.path]} onClose={()=>setSelected(null)}/>}</div>
}
