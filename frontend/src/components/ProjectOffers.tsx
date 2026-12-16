import { useState } from 'react';
import { App, Button, Drawer, Empty, Input, Popconfirm, Space, Typography } from 'antd';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '../api/client';
import { useAuth } from '../hooks/useAuth';

type Offer = { id: string; key: string; title: string; owner: string | null };

function useOffers(team: string) {
  const { user } = useAuth();
  return useQuery({
    queryKey: ['issues', 'project-offers', team, user?.id],
    enabled: !!team && !!user && (user.role !== 'manager' || user.default_team === team),
    queryFn: ({ signal }) => api.get<Offer[]>('/issues/project-offers', { team }, signal),
    staleTime: 30_000,
  });
}

function Classify({ team, offer }: { team: string; offer: Offer }) {
  const { message } = App.useApp();
  const qc = useQueryClient();
  const save = useMutation({
    mutationFn: () => api.put('/issues/' + offer.id + '/project', { team }),
    onSuccess: () => { message.success(offer.key + ' в категории «Проекты»'); },
    onError: (error) => { message.error(error.message); },
    onSettled: async () => {
      await Promise.all(['issues','backlog','projects','planning','analytics'].map(
        name => qc.invalidateQueries({ queryKey: [name] })));
    },
  });
  return <span onClick={event => event.stopPropagation()}>
    <Popconfirm title={'Отнести ' + offer.key + ' к проектам?'}
      description="Общая категория изменится для всех команд. Состав планов сохранится."
      okText="Отнести к проектам" cancelText="Отмена" onConfirm={() => save.mutate()}>
      <Button type="primary" size="small" loading={save.isPending}>Отнести к проектам</Button>
    </Popconfirm>
  </span>;
}

export function ContextProject({ team, id, issueKey }: { team: string; id?: string; issueKey?: string }) {
  const { data } = useOffers(team);
  const offer = data?.find(item => item.id === id || item.key === issueKey);
  if (!offer && issueKey) return null;
  return offer ? <Classify team={team} offer={offer} /> : <Typography.Text type="secondary">контекст</Typography.Text>;
}

export function ProjectOffers({ team }: { team: string }) {
  const { data, isError } = useOffers(team);
  const [open, setOpen] = useState(false);
  const [search, setSearch] = useState('');
  if (isError) return <Typography.Text type="warning">Не удалось загрузить инициативы</Typography.Text>;
  if (!data?.length && !open) return null;
  const rows = data?.filter(i => [i.key, i.title, i.owner].join(' ').toLowerCase().includes(search.trim().toLowerCase()));
  return <>
    <Button size="small" onClick={() => setOpen(true)}>Без категории · {data?.length ?? 0}</Button>
    <Drawer title="Инициативы без категории" size="large" open={open}
      onClose={() => { setOpen(false); setSearch(''); }}>
      <Space orientation="vertical" size="middle" style={{width:'100%'}}>
        <Typography.Text>{team} участвует в этих инициативах. Их можно отнести к проектам до появления эпиков.</Typography.Text>
        <Input allowClear value={search} placeholder="Ключ, название или продуктовая команда"
          onChange={event => setSearch(event.target.value)} />
        {!rows?.length && <Empty description={search ? 'Совпадений нет' : 'Все инициативы разобраны'} />}
        {rows?.map(item => <div key={item.id} style={{display:'flex', alignItems:'center', gap:16,
          justifyContent:'space-between', flexWrap:'wrap', borderTop:'1px solid var(--hairline)', paddingTop:14}}>
          <div style={{flex:'1 1 270px',overflowWrap:'anywhere'}}>
            <strong>{item.key}</strong> · {item.title}
            <div><Typography.Text type="secondary">{item.owner || 'Продуктовая команда не указана'}</Typography.Text></div>
          </div>
          <Classify team={team} offer={item} />
        </div>)}
      </Space>
    </Drawer>
  </>;
}
