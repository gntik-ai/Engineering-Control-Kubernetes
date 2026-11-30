import {
  Badge,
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
import { apiUrl, useResource } from '../api';
import { LoadError, TableFrame, When, mono } from '../parts';

type Lane = {
  id: string | null;
  name: string;
  provider: string;
  kind: 'subscription' | 'api' | 'waiting';
  width: number | null;
  paused: boolean;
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
type Calls = {
  hours: number;
  holding: boolean;
  lanes: Lane[];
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

/** The calls to models: what is out and what waits now, account by account, and what
 * the last day was like. Nothing is held back by this page yet. */
export function CallsPage() {
  const calls = useResource<Calls>(apiUrl('calls'), 5_000, { keepPreviousData: true });
  const data = calls.data;
  return (
    <Page title="Calls">
      <p className="text-[13px] text-muted-foreground">
        Every call to a model leaves a ticket here: who asked, which model through which account, when it was sent
        and when it came back. A call to a subscription waits its turn: an account takes as many at once as it is
        set to under Accounts (“Sandboxes at once”), and when one comes back the call that joined first is sent. A
        call to an API key is not held back yet.
        {data && data.unnamed > 0
          ? ` ${whole(data.unnamed)} of the last day’s ${whole(data.counted)} calls did not say who asked.`
          : ''}
      </p>
      <LoadError resource={calls} />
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
                    </TableCell>
                    <TableCell>
                      {KIND[lane.kind]} · {lane.provider}
                    </TableCell>
                    <TableCell className={mono + ' text-right'}>{lane.width ?? 'No limit'}</TableCell>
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
      <Tickets caption="Out and waiting now" tickets={data?.open} empty="No call is out and none waits." />
      <Tickets caption="Came back last" tickets={data?.recent.slice(0, 30)} empty="No call has come back in the last day." />
    </Page>
  );
}
