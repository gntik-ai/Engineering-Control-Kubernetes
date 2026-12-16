import {
  Alert,
  Badge,
  Button,
  Page,
  Skeleton,
  Table,
  TableBody,
  TableCaption,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@gntik-ai/ui';
import { useState } from 'react';
import { apiUrl, postJson, useResource } from '../api';
import { Confirm } from '../confirm';
import { LoadError, TableFrame, When, mono } from '../parts';
import { BASE, RouterLink } from '../router';

type Lane = {
  id: string | null;
  name: string;
  provider: string;
  kind: 'subscription' | 'api' | 'waiting';
  width: number | null;
  paused: boolean;
  /** Its provider said it is busy: nothing is sent to it before then. */
  closed_until: string | null;
  closed_why: string | null;
  /** The models that have a lane of their own, each with how many calls at once. */
  model_lanes: Record<string, number>;
  /** The models it refuses for now while it takes the others, each until when. */
  closed_models?: Record<string, string>;
  out: number;
  waiting: number;
  calls: number;
  failed: number;
  busy: number;
  most_at_once: number;
  seconds: number | null;
  waited: number | null;
  longest_wait: number | null;
  models: Record<string, number>;
  /** The runs that have calls out of the lane or waiting for it. */
  in_line?: { run_id: string | null; workflow: string; klass: LineRun['klass']; out: number; waiting: number }[];
  /** What stands still in the lane. */
  still?: Still[];
};
/** A lane, or the line itself, that stands still: what is wrong and since when. */
type Still = {
  lane: string;
  name: string;
  kind: 'emptied' | 'out_long' | 'closed' | 'grows';
  since: string | null;
  text: string;
  run_id?: string | null;
};
type Ticket = {
  id: string;
  door: 'question' | 'step';
  state: 'waiting' | 'out' | 'done' | 'failed' | 'lost';
  provider: string;
  model: string;
  account: string | null;
  workflow: string;
  about: string;
  joined_at: string | null;
  sent_at: string | null;
  ended_at: string | null;
  waited: number | null;
  took: number | null;
  outcome: string;
  tokens: number | null;
};
type LineRun = {
  run_id: string;
  workflow: string;
  klass: 'now' | 'work' | 'run' | 'auto';
  says: string;
  out: number;
  waiting: number;
  mark: 'front' | 'held' | null;
  since: string | null;
  /** How many calls go before the first of its own that waits, and about how long that is. */
  in_front?: number | null;
  about_seconds?: number | null;
};
type Calls = {
  hours: number;
  holding: boolean;
  /** The one switch: while the line is being emptied nothing new is sent. */
  line: { draining: boolean; since: string | null; out: number; waiting: number };
  /** What stands still, of every lane and of the line itself. */
  still?: Still[];
  lanes: Lane[];
  runs: LineRun[];
  open: Ticket[];
  recent: Ticket[];
  counted: number;
  unnamed: number;
};

const whole = (value: number) => value.toLocaleString('en');
/** A span of time as it is said: seconds below two minutes, minutes above. */
const span = (seconds: number | null) =>
  seconds === null ? '' : seconds < 120 ? `${Math.round(seconds)} s` : `${Math.round(seconds / 60)} min`;
const KIND: Record<Lane['kind'], string> = {
  subscription: 'Subscription',
  api: 'API key',
  waiting: 'No account yet',
};
const STATE: Record<Ticket['state'], { label: string; tone: 'info' | 'warning' | 'success' | 'destructive' | 'neutral' }> = {
  out: { label: 'Out', tone: 'info' },
  waiting: { label: 'Waiting its turn', tone: 'warning' },
  done: { label: 'Came back', tone: 'success' },
  failed: { label: 'Failed', tone: 'destructive' },
  lost: { label: 'Lost', tone: 'neutral' },
};
const CLASS: Record<LineRun['klass'], string> = {
  now: 'you are waiting for it',
  work: 'work on items',
  run: 'a run you started',
  auto: 'runs by itself',
};
/** The widest a lane can be set: the sandboxes of a subscription, the questions of an API key. */
const WIDEST: Record<'subscription' | 'api', number> = { subscription: 8, api: 64 };
/** Who a call is for, in a few words. */
const forWhom = (ticket: Ticket) =>
  [ticket.workflow || 'Not said', ticket.about].filter(Boolean).join(' · ');

function Tickets({ caption, tickets, empty }: { caption: string; tickets: Ticket[] | undefined; empty: string }) {
  return (
    <section className="grid gap-2">
      <h2 className="text-sm font-semibold text-foreground">{caption}</h2>
      <TableFrame>
        <Table>
          <TableCaption className="sr-only">{caption}</TableCaption>
          <TableHeader>
            <TableRow>
              <TableHead>For</TableHead>
              <TableHead>Model</TableHead>
              <TableHead>Account</TableHead>
              <TableHead>State</TableHead>
              <TableHead>Joined</TableHead>
              <TableHead className="text-right">Waited</TableHead>
              <TableHead className="text-right">Took</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {!tickets ? (
              <TableRow>
                <TableCell colSpan={7}>
                  <Skeleton className="h-4 w-full" />
                </TableCell>
              </TableRow>
            ) : tickets.length === 0 ? (
              <TableRow>
                <TableCell colSpan={7} className="text-muted-foreground">
                  {empty}
                </TableCell>
              </TableRow>
            ) : (
              tickets.map((ticket) => (
                <TableRow key={ticket.id}>
                  <TableCell className="max-w-[28rem] truncate" title={forWhom(ticket)}>
                    {forWhom(ticket)}
                  </TableCell>
                  <TableCell className={mono}>{ticket.model || ticket.provider}</TableCell>
                  <TableCell>{ticket.account ?? ''}</TableCell>
                  <TableCell>
                    <Badge tone={STATE[ticket.state].tone} size="sm">
                      {STATE[ticket.state].label}
                    </Badge>
                    {ticket.outcome ? <span className="ms-2 text-muted-foreground">{ticket.outcome}</span> : null}
                  </TableCell>
                  <TableCell>
                    <When value={ticket.joined_at} />
                  </TableCell>
                  <TableCell className={mono + ' text-right'}>{span(ticket.waited)}</TableCell>
                  <TableCell className={mono + ' text-right'}>{span(ticket.took)}</TableCell>
                </TableRow>
              ))
            )}
          </TableBody>
        </Table>
      </TableFrame>
    </section>
  );
}

/** The runs that have calls in the line: whose turn comes when, and what the
 * administrator says of each. */
function Runs({ runs, reload }: { runs: LineRun[] | undefined; reload: () => void }) {
  const [pending, setPending] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  if (!runs || runs.length === 0) return null;
  const say = (run: LineRun, action: 'front' | 'hold' | 'release') => {
    setPending(run.run_id + action);
    setProblem(null);
    postJson(`calls/runs/${run.run_id}/${action}`)
      .then(reload)
      .catch((error: unknown) => setProblem(error instanceof Error ? error.message : 'It could not be changed.'))
      .finally(() => setPending(null));
  };
  return (
    <section className="grid gap-2">
      <h2 className="text-sm font-semibold text-foreground">Whose turn it is</h2>
      <p className="text-[13px] text-muted-foreground">
        The runs that wait for the same account are served in turn, one call each, so that a short run is not behind
        a long one. What you are waiting for goes first, then work on items, then the runs you started, then what
        runs by itself; one call in ten goes to the last of these that waits. A run put in front goes before all of
        that. A held run sends nothing until it is let go; what it has out still comes back.
      </p>
      {problem ? <Alert tone="destructive" title={problem} /> : null}
      <TableFrame>
        <Table>
          <TableCaption className="sr-only">Runs in the line</TableCaption>
          <TableHeader>
            <TableRow>
              <TableHead>Run</TableHead>
              <TableHead>Its turn</TableHead>
              <TableHead className="text-right">Out</TableHead>
              <TableHead className="text-right">Waiting</TableHead>
              <TableHead className="text-right">Go before it</TableHead>
              <TableHead className="text-right">About</TableHead>
              <TableHead>Since</TableHead>
              <TableHead className="w-64" />
            </TableRow>
          </TableHeader>
          <TableBody>
            {runs.map((run) => (
              <TableRow key={run.run_id}>
                <TableCell title={run.run_id}>{run.workflow || 'A run with nothing in the line'}</TableCell>
                <TableCell>
                  {run.mark === 'front' ? (
                    <Badge tone="info" size="sm">
                      In front
                    </Badge>
                  ) : run.mark === 'held' ? (
                    <Badge tone="warning" size="sm">
                      Held
                    </Badge>
                  ) : (
                    run.says
                  )}
                </TableCell>
                <TableCell className={mono + ' text-right'}>{whole(run.out)}</TableCell>
                <TableCell className={mono + ' text-right'}>{whole(run.waiting)}</TableCell>
                <TableCell className={mono + ' text-right'}>
                  {run.in_front === null || run.in_front === undefined ? '' : whole(run.in_front)}
                </TableCell>
                <TableCell className={mono + ' text-right'}>{span(run.about_seconds ?? null)}</TableCell>
                <TableCell>
                  <When value={run.since} />
                </TableCell>
                <TableCell className="text-right">
                  <span className="inline-flex flex-wrap justify-end gap-1.5">
                    {run.mark ? (
                      <Button
                        size="sm"
                        variant="secondary"
                        loading={pending === run.run_id + 'release'}
                        disabled={pending !== null}
                        onClick={() => say(run, 'release')}
                      >
                        {run.mark === 'held' ? 'Let it go' : 'Back to its turn'}
                      </Button>
                    ) : null}
                    {run.mark !== 'front' ? (
                      <Button
                        size="sm"
                        variant="secondary"
                        loading={pending === run.run_id + 'front'}
                        disabled={pending !== null}
                        onClick={() => say(run, 'front')}
                      >
                        Put in front
                      </Button>
                    ) : null}
                    {run.mark !== 'held' ? (
                      <Button
                        size="sm"
                        variant="secondary"
                        loading={pending === run.run_id + 'hold'}
                        disabled={pending !== null}
                        onClick={() => say(run, 'hold')}
                      >
                        Hold
                      </Button>
                    ) : null}
                  </span>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </TableFrame>
    </section>
  );
}

/** What stands still: a call out for far longer than calls of its lane take, a lane closed for
 * more than an hour, calls that wait while none is sent, a line left emptied. */
function StandsStill({ still }: { still: Still[] | undefined }) {
  if (!still || still.length === 0) return null;
  return (
    <section className="grid gap-2" id="calls-still">
      <h2 className="text-sm font-semibold text-foreground">Standing still</h2>
      {still.map((entry) => (
        <Alert
          key={entry.lane + entry.kind}
          tone={entry.kind === 'closed' ? 'info' : 'warning'}
          title={entry.text}
          description={
            <>
              {entry.since ? (
                <>
                  Since <When value={entry.since} />.{' '}
                </>
              ) : null}
              {entry.run_id ? <RouterLink href={`${BASE}/run?id=${entry.run_id}`}>Open the run</RouterLink> : null}
            </>
          }
        />
      ))}
    </section>
  );
}

/** A lane widened, narrowed, closed or opened where it stands. It is the account's own
 * setting, the same as under Accounts. */
function LaneWidth({ lane, reload }: { lane: Lane; reload: () => void }) {
  const [pending, setPending] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [closing, setClosing] = useState(false);
  if (!lane.id || lane.kind === 'waiting' || lane.width === null) return <>{lane.width ?? ''}</>;
  const kind = lane.kind;
  const wide = lane.width;
  const change = (what: string, body: Record<string, unknown>) => {
    setPending(what);
    setProblem(null);
    postJson(`accounts/${lane.id}/update`, body)
      .then(reload)
      .catch((error: unknown) => setProblem(error instanceof Error ? error.message : 'It could not be changed.'))
      .finally(() => setPending(null));
  };
  const width = (to: number) =>
    change(to > wide ? 'wider' : 'narrower', kind === 'subscription' ? { max_concurrent: to } : { questions_at_once: to });
  return (
    <span className="inline-flex flex-col items-end gap-1">
      <span className="inline-flex items-center gap-1">
        <Button
          size="sm"
          variant="ghost"
          aria-label={`Narrow the lane of ${lane.name} to ${wide - 1}`}
          disabled={pending !== null || wide <= 1}
          loading={pending === 'narrower'}
          onClick={() => width(wide - 1)}
        >
          −
        </Button>
        <span className="min-w-6 text-center">{wide}</span>
        <Button
          size="sm"
          variant="ghost"
          aria-label={`Widen the lane of ${lane.name} to ${wide + 1}`}
          disabled={pending !== null || wide >= WIDEST[kind]}
          loading={pending === 'wider'}
          onClick={() => width(wide + 1)}
        >
          +
        </Button>
      </span>
      <Button
        size="sm"
        variant="ghost"
        disabled={pending !== null}
        loading={pending === 'open'}
        onClick={() => (lane.paused ? change('open', { paused: false }) : setClosing(true))}
      >
        {lane.paused ? 'Open the lane' : 'Close the lane'}
      </Button>
      {problem ? <span className="max-w-48 text-left font-sans text-[12px] text-destructive">{problem}</span> : null}
      {closing ? (
        <Confirm
          title={`Close the lane of ${lane.name}?`}
          about={
            'The account is paused: no call is sent to it until you open it again. ' +
            (lane.out ? `${lane.out === 1 ? 'The call that is out comes' : `The ${whole(lane.out)} calls that are out come`} back. ` : '') +
            (lane.waiting
              ? `${lane.waiting === 1 ? '1 call waits for it and is' : `${whole(lane.waiting)} calls wait for it and are`} asked elsewhere, or again later. `
              : '') +
            'It is the same as pausing it under Accounts.'
          }
          action="Close the lane"
          run={() => postJson(`accounts/${lane.id}/update`, { paused: true })}
          onClose={() => setClosing(false)}
          onDone={reload}
        />
      ) : null}
    </span>
  );
}

/** The one switch of the line: emptied, nothing new is sent and what is out comes back. */
function LineSwitch({ line, reload }: { line: Calls['line'] | undefined; reload: () => void }) {
  const [asking, setAsking] = useState(false);
  const [pending, setPending] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  if (!line) return null;
  const letGo = () => {
    setPending(true);
    setProblem(null);
    postJson('calls/line', { draining: false })
      .then(reload)
      .catch((error: unknown) => setProblem(error instanceof Error ? error.message : 'It could not be changed.'))
      .finally(() => setPending(false));
  };
  return (
    <section className="grid gap-2 rounded-lg border border-border p-3">
      <h2 className="text-sm font-semibold text-foreground">Emptying the line</h2>
      {problem ? <Alert tone="destructive" title={problem} /> : null}
      {line.draining ? (
        <>
          <Alert
            tone={line.out === 0 ? 'success' : 'warning'}
            title={
              line.out === 0
                ? 'The line is empty: nothing is out. A deployment loses no call now.'
                : `The line is being emptied: ${line.out === 1 ? '1 call is' : whole(line.out) + ' calls are'} still out.`
            }
            description={
              <>
                Nothing new is sent since <When value={line.since} />.{' '}
                {line.waiting
                  ? `${line.waiting === 1 ? '1 call waits and keeps its place' : whole(line.waiting) + ' calls wait and keep their place'}; `
                  : ''}
                what waited when a process is restarted is asked again. Let it go again when the deployment is
                made.
              </>
            }
          />
          <div>
            <Button loading={pending} onClick={letGo}>
              Let the line go again
            </Button>
          </div>
        </>
      ) : (
        <>
          <p className="text-[13px] text-muted-foreground">
            Before a deployment: nothing new is sent, and what is out comes back and is counted. What waits keeps
            its place and holds nothing. When nothing is out, restarting the platform loses no call. Now{' '}
            {line.out === 1 ? '1 call is' : `${whole(line.out)} calls are`} out and {whole(line.waiting)}{' '}
            {line.waiting === 1 ? 'waits' : 'wait'}.
          </p>
          <div>
            <Button variant="secondary" onClick={() => setAsking(true)}>
              Empty the line
            </Button>
          </div>
        </>
      )}
      {asking ? (
        <Confirm
          title="Empty the line of calls?"
          about="No call is sent to any model, for any project, until you let the line go again: runs, reviews, work on items and the supervisor all wait. What is out comes back and is counted."
          action="Empty the line"
          run={() => postJson('calls/line', { draining: true })}
          onClose={() => setAsking(false)}
          onDone={reload}
        />
      ) : null}
    </section>
  );
}

/** The calls to models: what is out and what waits now, account by account, and what
 * the last day was like. */
export function CallsPage() {
  const calls = useResource<Calls>(apiUrl('calls'), 5_000, { keepPreviousData: true });
  const data = calls.data;
  return (
    <Page title="Calls">
      <p className="text-[13px] text-muted-foreground">
        Every call to a model leaves a ticket here: who asked, which model through which account, when it was sent
        and when it came back. Every call waits its turn in the lane of its account: an account takes as many at once
        as it is set to under Accounts (the sandboxes of a subscription, the questions of an API key, four unless
        it says otherwise), and when one comes back the call whose turn it is is sent. A model can have a narrower
        lane of its own. When a provider says it is busy, the lane is closed for as long as it asked; the call
        that was refused goes first when it opens. A call holds its share of a project’s review tokens from when it
        is sent, not while it waits; one that does not fit beside those that are out waits for them. A lane is
        widened, narrowed, closed and opened here, where it stands; what stands still is said above the lanes and
        told to you.
        {data && data.unnamed > 0
          ? ` ${whole(data.unnamed)} of the last day’s ${whole(data.counted)} calls did not say who asked.`
          : ''}
      </p>
      <LoadError resource={calls} />
      <StandsStill still={data?.still} />
      <LineSwitch line={data?.line} reload={calls.reload} />
      <section className="grid gap-2">
        <h2 className="text-sm font-semibold text-foreground">Account by account, the last day</h2>
        <TableFrame>
          <Table>
            <TableCaption className="sr-only">Calls by account</TableCaption>
            <TableHeader>
              <TableRow>
                <TableHead>Account</TableHead>
                <TableHead>Through</TableHead>
                <TableHead className="text-right">At once, as set</TableHead>
                <TableHead className="text-right">Out now</TableHead>
                <TableHead className="text-right">Waiting</TableHead>
                <TableHead className="text-right">Calls</TableHead>
                <TableHead className="text-right">Most at once</TableHead>
                <TableHead className="text-right">A call takes</TableHead>
                <TableHead className="text-right">Waited, longest</TableHead>
                <TableHead className="text-right">Failed</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {!data ? (
                <TableRow>
                  <TableCell colSpan={10}>
                    <Skeleton className="h-4 w-full" />
                  </TableCell>
                </TableRow>
              ) : data.lanes.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={10} className="text-muted-foreground">
                    No account, and no call yet.
                  </TableCell>
                </TableRow>
              ) : (
                data.lanes.map((lane) => (
                  <TableRow key={lane.id ?? lane.name}>
                    <TableCell title={Object.entries(lane.models).map(([model, count]) => `${model}: ${count}`).join(', ')}>
                      {lane.name}
                      {lane.paused ? (
                        <Badge tone="warning" size="sm" className="ms-2">
                          Paused
                        </Badge>
                      ) : null}
                      {lane.closed_until ? (
                        <div className="text-[12px] text-muted-foreground" title={lane.closed_why ?? undefined}>
                          <Badge tone="warning" size="sm">
                            Closed
                          </Badge>{' '}
                          until <When value={lane.closed_until} />
                          {lane.closed_why ? `: ${lane.closed_why}` : ': the provider said it is busy'}
                        </div>
                      ) : null}
                      {Object.entries(lane.closed_models ?? {}).map(([model, until]) => (
                        <div key={`closed-${model}`} className="text-[12px] text-muted-foreground">
                          <Badge tone="warning" size="sm">
                            Model closed
                          </Badge>{' '}
                          {model || 'Its own model'} until <When value={until} />: its other models work
                        </div>
                      ))}
                      {(lane.in_line ?? []).map((run) => (
                        <div key={run.run_id ?? run.workflow} className="text-[12px] text-muted-foreground">
                          {run.run_id ? (
                            <RouterLink href={`${BASE}/run?id=${run.run_id}`}>{run.workflow || 'A run'}</RouterLink>
                          ) : (
                            run.workflow || 'Not said'
                          )}{' '}
                          ({CLASS[run.klass]}):{' '}
                          {[run.out ? `${whole(run.out)} out` : '', run.waiting ? `${whole(run.waiting)} waiting` : '']
                            .filter(Boolean)
                            .join(', ')}
                        </div>
                      ))}
                    </TableCell>
                    <TableCell>
                      {KIND[lane.kind]} · {lane.provider}
                    </TableCell>
                    <TableCell className={mono + ' text-right'}>
                      <LaneWidth lane={lane} reload={calls.reload} />
                      {Object.entries(lane.model_lanes ?? {}).map(([model, wide]) => (
                        <div key={model} className="text-[12px] text-muted-foreground">
                          {model}: {wide}
                        </div>
                      ))}
                    </TableCell>
                    <TableCell className={mono + ' text-right'}>{whole(lane.out)}</TableCell>
                    <TableCell className={mono + ' text-right'}>{whole(lane.waiting)}</TableCell>
                    <TableCell className={mono + ' text-right'}>{whole(lane.calls)}</TableCell>
                    <TableCell className={mono + ' text-right'}>{lane.calls ? whole(lane.most_at_once) : ''}</TableCell>
                    <TableCell className={mono + ' text-right'}>{span(lane.seconds)}</TableCell>
                    <TableCell className={mono + ' text-right'}>{span(lane.longest_wait)}</TableCell>
                    <TableCell className={mono + ' text-right'}>
                      {lane.failed ? `${whole(lane.failed)}${lane.busy ? `, ${whole(lane.busy)} as busy` : ''}` : ''}
                    </TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </TableFrame>
      </section>
      <Runs runs={data?.runs} reload={calls.reload} />
      <Tickets caption="Out and waiting now" tickets={data?.open} empty="No call is out and none waits." />
      <Tickets caption="Came back last" tickets={data?.recent.slice(0, 30)} empty="No call has come back in the last day." />
    </Page>
  );
}
