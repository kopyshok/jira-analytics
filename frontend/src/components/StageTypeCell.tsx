import {App,Select,Typography} from 'antd';
import {useQueryClient} from '@tanstack/react-query';
import {useState} from 'react';
import {api} from '../api/client';
import type {IssueTreeRootNode} from '../types/api';

export default function StageTypeCell({row,refresh}:{row:IssueTreeRootNode;refresh:()=>Promise<void>}){
  const qc=useQueryClient();
  const {message,modal}=App.useApp();
  const [saving,setSaving]=useState(false);
  const info=row.stage_info;
  if(!info)return null;
  const {kind,manual,team,linked}=info;
  const auto=info.auto==='conflict'?'Конфликт масок':info.auto==='discovery'?'Discovery':info.auto==='delivery'?'Delivery':'Нет совпадения';
  async function save(value:string){
    setSaving(true);
    try{
      await api.put('/issues/'+row.id+'/stage-type',{team,previous:kind,kind:value,linked});
      await Promise.all(['issues','backlog','projects','planning'].map(k=>qc.invalidateQueries({queryKey:[k]})));
      await refresh();
      message.success('Тип этапа сохранён');
    }catch(e){message.error(e instanceof Error?e.message:'Тип не сохранён')}
    finally{setSaving(false)}
  }
  return <div onClick={e=>e.stopPropagation()}>
    <Select size="small" style={{width:154}} popupMatchSelectWidth={230} aria-label={'Тип этапа '+row.key}
      disabled={!!row.is_context||saving} loading={saving}
      value={manual?kind??undefined:'auto'} placeholder="Указать тип"
      options={[...(!linked?[{value:'auto',label:'Авто · '+auto}]:[]),{value:'discovery',label:'Discovery'},{value:'delivery',label:'Delivery'}]}
      onChange={v=>{
        if(linked)modal.confirm({title:'Изменить типы обоих этапов?',content:row.key+' и '+linked+' поменяются типами. Оценки и связь сохранятся.',onOk:()=>save(v)});
        else void save(v);
      }}/>
    {manual&&<div><Typography.Text type="secondary" style={{fontSize:12}}>{linked?'Связь · '+linked:'Вручную · '+team}</Typography.Text></div>}
  </div>
}
