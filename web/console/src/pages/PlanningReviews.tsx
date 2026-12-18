import { Alert, Button, Field, FieldLabel, Input, Link } from '@gntik-ai/ui';
import { useState } from 'react';
import { apiUrl, postJson, useResource } from '../api';
import { Confirm } from '../confirm';
import { LoadError } from '../parts';
import { recordUrl, reviewUrl } from '../router';
import { useSubmit } from './ProjectDialogs';

type RecordLink = { kind: string; id: string; title: string; decision?: string };
export type ReviewResult = {
  id?: string;
  status: string;
  status_label?: string;
  control_id?: string;
  questions?: string[];
  detail?: string;
  scanned?: number;
  parents?: RecordLink[];
  proposals?: RecordLink[];
};
type ReviewBudget = { limit: number | null; used: number; reserved: number; required: number | null };
type ReviewPage = {
  review_budget?: ReviewBudget;
  review_held?: ReviewHeld;
  status_labels?: Record<string, string>;
  usage_24h?: { requests: number; tokens: number };
  paused: boolean; by_runs?: boolean; counts: Record<string, number>; page: number; pages: number;
  provider: string | null; model: string | null; models: { provider: string; model: string }[];
  items: (RecordLink & ReviewResult)[];
};

export function RecordReview({ project, kind, id, result, reload, showPrefix = true }: {
  project: string; kind: string; id: string; result: ReviewResult; reload: () => void; showPrefix?: boolean;
}) {
  const retry = useSubmit(() => postJson('projects/' + encodeURIComponent(project) +
    '/planning-reviews/' + kind + '/' + id + '/retry', {}), reload);
  const canControl = !!result.control_id && ['running', 'queued', 'paused'].includes(result.status);
  const control = useSubmit(() => postJson('projects/' + encodeURIComponent(project) + '/planning-reviews/' + kind + '/' + id + '/pause',
    { control_id: result.control_id, paused: result.status !== 'paused' }), reload);
  const next = useSubmit(() => postJson('projects/' + encodeURIComponent(project) + '/planning-reviews/' + kind + '/' + id + '/next',
    { control_id: result.control_id }), reload);
  const proposals = result.proposals ?? [];
  const label = (showPrefix ? 'Planning review · ' : '') + (result.status_label ?? result.status)
    + (proposals.length ? ' (' + proposals.length + ')' : '');
  const canRetry = result.status === 'failed' || result.status === 'needs_input';
  if (!canControl && !canRetry && !proposals.length && !result.parents?.length && !result.scanned && !result.detail) {
    return <span className="text-xs text-muted-foreground">{label}</span>;
  }
  return <details className="text-sm">
    <summary className="cursor-pointer">{label}</summary>
    <div className="mt-1 grid gap-1">
      {!!result.scanned && <p>{result.scanned} records checked</p>}
      {result.questions?.map((q, index) => <p key={index}>{q}</p>)}
      {result.detail && <p>{result.detail}</p>}
      {!!result.parents?.length && <div>Parent matches<ul>{result.parents.map(p =>
        <li key={p.id}><Link href={recordUrl(project, p.kind, p.id)} underline="always">{p.title}</Link></li>)}</ul></div>}
      {!!proposals.length && <ul aria-label="Generated proposals">{proposals.map(p =>
        <li key={p.id}>{p.decision === 'dismissed' ? p.title + ' · Dismissed' :
          <Link href={recordUrl(project, p.kind, p.id)} underline="always">{p.title}</Link>}</li>)}</ul>}
      {canControl && <Button className="justify-self-start" size="sm" variant="secondary" disabled={control.pending}
        loading={control.pending} onClick={() => void control.submit()}>{result.status === 'paused' ? 'Resume' : 'Stop'}</Button>}
      {control.problem && <Alert tone="warning" title={control.problem} />}
      {result.status === 'queued' && !!result.control_id && <Button className="justify-self-start" size="sm" variant="secondary"
        disabled={next.pending} loading={next.pending} onClick={() => void next.submit()}>Review it next</Button>}
      {next.problem && <Alert tone="warning" title={next.problem} />}
      {canRetry && <Button className="justify-self-start" size="sm" variant="secondary"
        disabled={retry.pending} loading={retry.pending} onClick={() => void retry.submit()}>Retry review</Button>}
      {retry.problem && <Alert tone="destructive" title={retry.problem} />}
    </div>
  </details>;
}

/** Who holds what the review tokens count as held, and what nobody holds. */
export interface ReviewHeld {
  reserved: number;
  by_calls: number;
  by_evidence: number;
  by_records: number;
  by_nobody: number;
}

export function TokenBudget({ project, budget, held, reload }: { project: string; budget: ReviewBudget; held?: ReviewHeld; reload: () => void }) {
  const [entry, setEntry] = useState('');
  const [giving, setGiving] = useState(false);
  const [previous, setPrevious] = useState<number | null>(budget.limit);
  const limit = Number(entry);
  const available = Math.max(0, (budget.limit ?? 0) - budget.used - budget.reserved);
  const save = useSubmit(() => postJson('projects/' + encodeURIComponent(project) + '/review-budget', {
    expected_limit: previous, token_limit: limit,
  }), () => { setEntry(''); reload(); });
  return <section className="grid gap-2 rounded-xl border border-border bg-card p-5" aria-label="Review token budget">
    <h3 className="font-semibold">Review token budget</h3>
    <p className="text-sm text-muted-foreground">Automatic reviews, planning and coverage checks, and connection analysis share this project’s allowance.</p>
    {budget.limit !== null ? <p className="text-sm">{available.toLocaleString()} tokens available of {budget.limit.toLocaleString()} · {budget.used.toLocaleString()} metered
      {budget.reserved > 0 && <> · {budget.reserved.toLocaleString()} reserved for requests awaiting confirmed usage</>}</p>
      : <p className="text-sm">No token limit configured.</p>}
    {held && held.by_nobody > 0 && <div className="grid gap-2 rounded-lg border border-border p-3 text-sm">
      <p>
        <span className="font-medium text-foreground">{held.by_nobody.toLocaleString()} tokens are held by no call.</span>{' '}
        They are what calls held whose end nobody could tell: a request that went out and was never heard of again
        keeps what it held, in case it was answered and counted by the provider. Nothing gives them back by itself,
        and while they are held the project has that much less room.
        {held.by_calls + held.by_evidence + held.by_records > 0
          ? ` The other ${(held.by_calls + held.by_evidence + held.by_records).toLocaleString()} are held by calls that are out or by the evidence review, and stay.`
          : ''}
      </p>
      <div><Button size="sm" variant="secondary" onClick={() => setGiving(true)}>Give them back</Button></div>
    </div>}
    {giving && held ? <Confirm
      title={`Give back ${held.by_nobody.toLocaleString()} review tokens?`}
      about="They count as room again. If one of those calls was answered after all, what it used was never counted, and it is not counted now either. A run that is on hold for tokens is resumed by you afterwards."
      action="Give them back"
      run={() => postJson('projects/' + encodeURIComponent(project) + '/review-budget/unheld', { expected: held.by_nobody })}
      onClose={() => setGiving(false)}
      onDone={reload}
    /> : null}
    {budget.required !== null && <Alert tone="warning" title="Review spending is on hold">
      {budget.limit === 0 ? 'Authorize a positive limit to allow new model reviews.' :
        <>Authorize capacity for at least {budget.required.toLocaleString()} more tokens to continue queued work.</>}
    </Alert>}
    <form className="flex flex-wrap items-end gap-2" onSubmit={event => { event.preventDefault(); if (!save.pending && entry) void save.submit(); }}>
      <Field><FieldLabel>Total token limit</FieldLabel>
        <Input type="number" min={0} step={1} max={Number.MAX_SAFE_INTEGER} required value={entry}
          placeholder={budget.limit?.toString()} onChange={event => {
            if (!entry || !event.target.value) setPrevious(budget.limit);
            setEntry(event.target.value);
          }} />
      </Field>
      <Button type="submit" size="sm" variant="secondary" loading={save.pending}
        disabled={save.pending || !entry || !Number.isSafeInteger(limit) || limit < 0}>Authorize limit</Button>
    </form>
    {save.problem && <Alert tone="warning" title={save.problem} />}
  </section>;
}

export function PlanningReviews({ project }: { project: string }) {
  const path = 'projects/' + encodeURIComponent(project) + '/planning-reviews';
  const [page, setPage] = useState(1);
  const resource = useResource<ReviewPage>(apiUrl(path, { page }), 5000);
  const data = resource.data;
  return <>
    <p className="text-sm text-muted-foreground">The token budget, the limit in dollars, the model of these reviews and the switch that stops them are under <Link href={reviewUrl(project, 'settings')} underline="always">Reviews, Settings</Link>.</p>
    <section className="grid gap-3 rounded-xl border border-border bg-card p-5">
    <h3 className="font-semibold">Automatic planning reviews</h3>
    {data && <p className="text-sm text-muted-foreground">{data.paused ? 'Stopped' : 'Running'}{data.model ? ' · ' + data.model + (data.provider ? ' · ' + data.provider : '') : ' · no model chosen'}</p>}
    {data?.usage_24h && <p className="text-sm text-muted-foreground">Automatic review in the last 24 hours · {data.usage_24h.requests.toLocaleString()} recorded model calls · {data.usage_24h.tokens.toLocaleString()} tokens</p>}
    {data?.by_runs && <p role="status" className="text-sm">A run of Organize starts by itself in this project and organizes the records that arrive: these reviews are not asked. Those that asked a question before can still be answered below.</p>}
    {data?.paused && <p role="status" className="text-sm">Stopped · {(data.counts.queued ?? 0).toLocaleString()} queued for this project.</p>}
    <LoadError resource={resource} />
    {data && <>
      {!data.model && !!data.counts.queued && <Alert tone="warning" title="Choose the model of the planning reviews under Reviews, Settings to start the queued reviews." />}
      {!!data.items.length && <details>
        <summary className="cursor-pointer text-sm">Review history · {Object.entries(data.counts)
          .map(([state, n]) => n + ' ' + (data.status_labels?.[state] ?? state).toLowerCase()).join(' · ')}</summary>
        <ul className="divide-y divide-border">{data.items.map(j => <li key={j.kind + j.id} className="grid gap-1 py-2 text-sm">
          <Link href={recordUrl(project, j.kind, j.id)} underline="always">{j.title}</Link>
          <RecordReview project={project} kind={j.kind} id={j.id} result={j} reload={resource.reload} />
        </li>)}</ul>
        {data.pages > 1 && <div className="flex items-center gap-2">
          <Button size="sm" disabled={data.page <= 1} onClick={() => setPage(data.page - 1)}>Previous</Button>
          <span>{data.page} / {data.pages}</span>
          <Button size="sm" disabled={data.page >= data.pages} onClick={() => setPage(data.page + 1)}>Next</Button>
        </div>}
      </details>}
    </>}
  </section></>;
}
