import { Alert, Badge, Button, Link, SimpleSelect } from '@gntik-ai/ui';
import { useEffect, useState } from 'react';
import { ApiError, apiUrl, postJson, useResource } from '../api';
import { Confirm } from '../confirm';
import { IssueRef, LoadError, When } from '../parts';
import { RouterLink, placeUrl, recordUrl } from '../router';
import { type Model, type Run, dollars, isAsking, some, whole } from './ChoiceRun';

interface Quote {
  side: string;
  text: string;
  /** Whether the words are in the record. */
  found: boolean;
}
interface Place {
  place: string;
  says: string;
  /** What follows from it. */
  does: string;
  mark: string | null;
}
interface Answer {
  id: string;
  kind: string;
  called: string;
  number: number | null;
  url: string | null;
  title: string;
  /** agreed: two models say the same; differ: they do not; single: only one was asked. */
  stands: 'agreed' | 'differ' | 'single';
  stale: boolean;
  place: string;
  says: string;
  does: string;
  quote: Quote | null;
  capability: string | null;
  reason: string | null;
  checked: boolean;
  model: string | null;
  second: {
    model: string | null;
    place: string;
    says: string;
    quote: Quote | null;
    capability: string | null;
    reason: string | null;
  } | null;
  rounds: number;
  /** It can be taken with the others in one step. */
  together: boolean;
}
interface Sorted {
  service: string;
  places: Place[];
  counts: {
    unsorted: number;
    to_ask: number;
    waiting: number;
    aside: number;
    together: number;
    by_you: number;
    by_models: number;
    tied: number;
    by_mark: { mark: string; says: string; count: number }[];
  };
  plan: {
    to_ask: number;
    answer: Model | null;
    judge: Model | null;
    tokens: number;
    dollars: number | null;
    limit: number;
    spent: number;
    blocked: string | null;
  };
  can_start: boolean;
  why_not: string | null;
  run: Run | null;
  waiting: Answer[];
  placed: {
    id: string;
    kind: string;
    called: string;
    number: number | null;
    url: string | null;
    title: string;
    mark: string;
    says: string;
    quote: Quote | null;
    reason: string | null;
    models: string[];
  }[];
  failed: { id: string; title: string; detail: string }[];
}

const said = (error: unknown) =>
  error instanceof ApiError ? error.message : 'The change could not be made. Try again.';
const STANDS: Record<Answer['stands'], { says: string; tone: 'success' | 'warning' | 'neutral' }> = {
  agreed: { says: 'Two models say the same', tone: 'success' },
  differ: { says: 'The two models differ', tone: 'warning' },
  single: { says: 'One model was asked', tone: 'neutral' },
};
const RUN_SAID: Record<Run['state'], string> = {
  queued: 'A run is about to ask',
  running: 'A run is asking',
  paused: 'The run is stopped',
  held: 'The run is on hold',
  complete: 'The last run finished',
  cancelled: 'You ended the last run',
  failed: 'The last run failed',
};

/** A passage a model copied, with a warning where its words are not in the record. */
function Quoted({ quote }: { quote: Quote | null }) {
  if (!quote) return null;
  return (
    <span className="text-muted-foreground">
      {' '}
      &ldquo;{quote.text}&rdquo;
      {quote.found ? null : (
        <>
          {' '}
          <Badge tone="warning" size="sm">
            These words are not in the record
          </Badge>
        </>
      )}
    </span>
  );
}

function Named({ project, row }: { project: string; row: { kind: string; id: string; title: string } }) {
  return row.kind === 'epics' || row.kind === 'stories' ? (
    <Link href={recordUrl(project, row.kind, row.id)}>{row.title}</Link>
  ) : (
    <span className="font-medium text-foreground">{row.title}</span>
  );
}

/** One answer that waits: what each model said, and what you make of it. */
function Waiting({
  project,
  base,
  row,
  places,
  onDone,
}: {
  project: string;
  base: string;
  row: Answer;
  places: Place[];
  onDone: () => void;
}) {
  const given = places.filter((place) => place.mark);
  // Where the two differ, nothing is chosen beforehand: the choice is yours.
  const [place, setPlace] = useState<string | null>(
    row.stands === 'differ' || !given.some((entry) => entry.place === row.place) ? null : row.place,
  );
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const send = (choice: 'accept' | 'aside') => {
    setBusy(choice);
    setProblem(null);
    postJson(`${base}/sorting/${row.id}`, choice === 'accept' ? { choice, place } : { choice })
      .then(onDone)
      .catch((error: unknown) => setProblem(said(error)))
      .finally(() => setBusy(null));
  };
  const second = row.second;
  const chosen = given.find((entry) => entry.place === place);
  return (
    <li className="grid gap-2 rounded-lg border border-border p-3 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-xs text-muted-foreground">{row.called}</span>
        {row.number ? <IssueRef number={row.number} url={row.url} /> : null}
        <Named project={project} row={row} />
        <Badge tone={STANDS[row.stands].tone} size="sm">
          {STANDS[row.stands].says}
        </Badge>
        {row.stale ? (
          <Badge tone="warning" size="sm">
            The record changed since: the next run asks again
          </Badge>
        ) : null}
        {row.rounds ? (
          <Badge tone="warning" size="sm">
            They agreed only after one was told what the other chose
          </Badge>
        ) : null}
      </div>
      <p className="text-foreground">
        <span className="font-medium">{row.says}</span>
        {row.capability ? ` (${row.capability})` : ''}, says {row.model ?? 'the first model'}.
        <Quoted quote={row.quote} />
        {row.reason ? <span className="text-muted-foreground"> {row.reason}</span> : null}
      </p>
      {second && row.stands === 'differ' ? (
        <p className="text-foreground">
          <span className="font-medium">{second.says}</span>
          {second.capability ? ` (${second.capability})` : ''}, says {second.model ?? 'the second model'}.
          <Quoted quote={second.quote} />
          {second.reason ? <span className="text-muted-foreground"> {second.reason}</span> : null}
        </p>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        <div className="w-72 max-w-full">
          <SimpleSelect
            aria-label={`What ${row.title} is to the service`}
            value={place}
            placeholder="Choose what it is"
            items={given.map((entry) => ({ value: entry.place, label: entry.says }))}
            onValueChange={(next) => setPlace(next ?? null)}
          />
        </div>
        <Button size="sm" disabled={!place} loading={busy === 'accept'} onClick={() => send('accept')}>
          Give it this place
        </Button>
        <Button size="sm" variant="ghost" loading={busy === 'aside'} onClick={() => send('aside')}>
          Set aside
        </Button>
        {chosen ? <span className="text-xs text-muted-foreground">{chosen.does}</span> : null}
      </div>
      {problem ? <Alert tone="destructive" title={problem} onDismiss={() => setProblem(null)} /> : null}
    </li>
  );
}

/**
 * The sorting of what one replacement touches: on the administrator's word two models
 * say of each open record that names the old service what it is to it. What changes
 * nothing is kept where both agree; the rest waits here.
 */
export function Sorting({ project, id }: { project: string; id: string }) {
  const base = `projects/${encodeURIComponent(project)}/replacements/${id}`;
  const [fast, setFast] = useState(false);
  const sorted = useResource<Sorted>(apiUrl(base + '/sorting'), fast ? 4000 : 30000, { keepPreviousData: true });
  const [asking, setAsking] = useState(false);
  const [taking, setTaking] = useState(false);
  const [showPlaced, setShowPlaced] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const data = sorted.data;
  useEffect(() => setFast(isAsking(data?.run ?? null)), [data]);
  const control = (action: 'stop' | 'resume' | 'end') => {
    setBusy(action);
    setProblem(null);
    postJson(base + '/sorting/control', { action })
      .then(() => sorted.reload())
      .catch((error: unknown) => setProblem(said(error)))
      .finally(() => setBusy(null));
  };
  if (!data) return <LoadError resource={sorted} />;
  const { plan, run, counts } = data;
  const live = run ? ['queued', 'running', 'paused', 'held'].includes(run.state) : false;
  const placedAll = counts.by_you + counts.by_models;
  return (
    <div className="grid gap-2 rounded-lg border border-border p-3">
      <h3 className="font-medium text-foreground">What each record is to {data.service}</h3>
      <p className="text-xs text-muted-foreground">
        On your word, two models of different makers say of each open Epic, User Story, Issue and bug that names{' '}
        {data.service} what it is to it, each with the passage that shows it and without seeing the other. Where both
        say at once that a record is part of the migration, or only names the service in passing, that is kept: it holds
        and closes nothing, and you can change it on the record. Everything else waits for you. Nothing is closed,
        rewritten or sent to GitHub by this. The models are those of{' '}
        <Link render={<RouterLink href={placeUrl(project, 'settings')} />}>Reviews, Settings</Link>.
      </p>
      <LoadError resource={sorted} />
      <p className="text-foreground">
        {placedAll
          ? `${some(placedAll, 'record has', 'records have')} a place: ${data.counts.by_mark
              .map((entry) => `${whole(entry.count)} ${entry.says.toLowerCase()}`)
              .join(
                ', ',
              )}. ${whole(counts.by_you)} by your word, ${whole(counts.by_models)} by two models that agreed. `
          : ''}
        {counts.tied
          ? `${some(counts.tied, 'Issue is', 'Issues are')} the migration by an approved link, without a model. `
          : ''}
        {counts.unsorted
          ? `${some(counts.unsorted, 'open record names', 'open records name')} it without a place${
              counts.waiting ? `, ${whole(counts.waiting)} of them with an answer that waits for you` : ''
            }${counts.aside ? `, ${whole(counts.aside)} set aside` : ''}.`
          : 'No open record names it without a place.'}
      </p>
      {!live && plan.to_ask ? (
        <p className="text-foreground">
          A run would ask about {some(plan.to_ask, 'record', 'records')}
          {plan.answer
            ? `: ${plan.answer.model} answers${plan.judge ? `, and ${plan.judge.model} answers again` : ''}. It is likely to cost ${
                plan.dollars === null ? 'a sum its account does not say' : 'about ' + dollars(plan.dollars)
              } and ${whole(plan.tokens)} tokens; ${dollars(plan.spent)} of this month's ${dollars(plan.limit)} are spent.`
            : '.'}
        </p>
      ) : null}
      {!live && plan.to_ask && data.why_not ? <Alert tone="warning" title={data.why_not} /> : null}
      {!live && plan.to_ask ? (
        <div>
          <Button size="sm" disabled={!data.can_start} onClick={() => setAsking(true)}>
            Sort {plan.to_ask === 1 ? 'the record' : `the ${whole(plan.to_ask)} records`}
          </Button>
        </div>
      ) : null}
      {run ? (
        <div className="grid gap-2 rounded-lg border border-border p-3">
          <p className="text-foreground">
            {RUN_SAID[run.state]}
            {!live && run.ended_at ? ' ' : ''}
            {!live && run.ended_at ? <When value={run.ended_at} /> : null}: {whole(run.done)} of{' '}
            {some(run.total, 'record', 'records')} asked about
            {run.judge ? `, ${whole(run.judge.agreed)} with both models saying the same` : ''}
            {run.failed ? `, ${whole(run.failed)} without an answer` : ''}. {whole(run.spent)} tokens
            {run.cost !== null && run.cost !== undefined ? `, ${dollars(run.cost)}` : ''}.
          </p>
          {run.detail ? <p className="text-muted-foreground">{run.detail}</p> : null}
          {live ? (
            <div className="flex flex-wrap gap-2">
              {isAsking(run) ? (
                <Button size="sm" variant="secondary" loading={busy === 'stop'} onClick={() => control('stop')}>
                  Stop
                </Button>
              ) : (
                <Button size="sm" variant="secondary" loading={busy === 'resume'} onClick={() => control('resume')}>
                  Resume
                </Button>
              )}
              <Button size="sm" variant="ghost" loading={busy === 'end'} onClick={() => control('end')}>
                End the run
              </Button>
            </div>
          ) : null}
        </div>
      ) : null}
      {problem ? <Alert tone="destructive" title={problem} onDismiss={() => setProblem(null)} /> : null}
      {data.failed.length ? (
        <Alert
          tone="warning"
          title={`${some(data.failed.length, 'record got', 'records got')} no answer: ${data.failed
            .slice(0, 3)
            .map((row) => `${row.title} (${row.detail})`)
            .join('; ')}. The next run asks again.`}
        />
      ) : null}
      {data.waiting.length ? (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <h4 className="font-medium text-foreground">
              {some(counts.waiting, 'answer waits', 'answers wait')} for you
            </h4>
            {counts.together > 1 ? (
              <Button size="sm" variant="secondary" onClick={() => setTaking(true)}>
                Take the {whole(counts.together)} both models agree on
              </Button>
            ) : null}
          </div>
          <ul className="grid gap-2">
            {data.waiting.map((row) => (
              <Waiting
                key={row.id + row.place + row.stands}
                project={project}
                base={base}
                row={row}
                places={data.places}
                onDone={() => sorted.reload()}
              />
            ))}
          </ul>
        </>
      ) : null}
      {data.placed.length ? (
        <div className="grid gap-1">
          <div>
            <Button size="sm" variant="ghost" aria-expanded={showPlaced} onClick={() => setShowPlaced(!showPlaced)}>
              {some(counts.by_models, 'record', 'records')} placed by two models that agreed
            </Button>
          </div>
          {showPlaced ? (
            <ul className="grid gap-1">
              {data.placed.map((row) => (
                <li key={row.id} className="grid gap-0.5 rounded-md border border-border p-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-xs text-muted-foreground">{row.called}</span>
                    {row.number ? <IssueRef number={row.number} url={row.url} /> : null}
                    <Named project={project} row={row} />
                    <Badge tone="info" size="sm">
                      {row.says}
                    </Badge>
                    <span className="text-xs text-muted-foreground">{row.models.join(' and ')}</span>
                  </div>
                  <p className="text-xs">
                    <Quoted quote={row.quote} />
                    {row.reason ? <span className="text-muted-foreground"> {row.reason}</span> : null}
                  </p>
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
      {asking ? (
        <Confirm
          title={`Sort what names ${data.service}?`}
          about={`${plan.answer?.model ?? 'A model'} is asked about ${some(plan.to_ask, 'record', 'records')}${
            plan.judge ? `, and ${plan.judge.model} is asked the same without seeing the answer` : ''
          }. The title and the text of each are sent. It is likely to cost ${
            plan.dollars === null ? 'a sum its account does not say' : 'about ' + dollars(plan.dollars)
          }. A record both say is part of the migration, or names the service in passing, is given that place; every other answer waits for you. Nothing is closed or rewritten.`}
          action="Sort them"
          run={() => postJson(base + '/sorting/runs')}
          onClose={() => setAsking(false)}
          onDone={() => sorted.reload()}
        />
      ) : null}
      {taking ? (
        <Confirm
          title={`Take the ${whole(counts.together)} answers both models agree on?`}
          about="Each record is given the place both models gave it at once, with a passage that is in the record. Work on the old service and what is worded by it are held from the stage “migrating” on; nothing is closed, rewritten or sent to GitHub. You can change the place of any record afterwards."
          action="Take them"
          run={() => postJson(base + '/sorting/accept')}
          onClose={() => setTaking(false)}
          onDone={() => sorted.reload()}
        />
      ) : null}
    </div>
  );
}
