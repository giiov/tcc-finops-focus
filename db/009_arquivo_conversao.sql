--caminho do arquivo dentro do bucket: <id do usuário>/<id da conversão>.csv (vazio nas conversões antigas)
alter table public.conversoes
  add column if not exists arquivo_path text;

--o caminho precisa começar pela pasta do próprio dono
alter table public.conversoes
  drop constraint if exists conversoes_arquivo_path_dono;
alter table public.conversoes
  add constraint conversoes_arquivo_path_dono
  check (arquivo_path is null or starts_with(arquivo_path, user_id::text || '/'));

--bucket privado
insert into storage.buckets (id, name, public)
values ('conversoes', 'conversoes', false)
on conflict (id) do nothing;

drop policy if exists "upload_proprio_csv" on storage.objects;
create policy "upload_proprio_csv"
  on storage.objects for insert to authenticated
  with check (bucket_id = 'conversoes' and (storage.foldername(name))[1] = (select auth.uid()::text));

drop policy if exists "leitura_proprio_csv" on storage.objects;
create policy "leitura_proprio_csv"
  on storage.objects for select to authenticated
  using (bucket_id = 'conversoes' and (storage.foldername(name))[1] = (select auth.uid()::text));

drop policy if exists "exclusao_proprio_csv" on storage.objects;
create policy "exclusao_proprio_csv"
  on storage.objects for delete to authenticated
  using (bucket_id = 'conversoes' and (storage.foldername(name))[1] = (select auth.uid()::text));