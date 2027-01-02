import {
  Alert,
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  CardTitle,
  Field,
  FieldDescription,
  FieldLabel,
  PasswordInput,
  Switch,
} from '@gntik-ai/ui';
import { useEffect, useState } from 'react';
import { apiUrl, postJson, useResource, type MergeRule, type WithoutAsking } from '../api';
import { LoadError } from '../parts';
import { useSubmit } from './ProjectDialogs';

/** What the supervisor may do in a project by itself: each lifts one confirmation. */
const AUTONOMY = [
  {
    key: 'work_unasked',
    label: 'The supervisor works on this project without being asked',
    says:
      'Off: the supervisor acts when you write to it, or when a run is in trouble. On: the platform looks at the ' +
      'project by rule and, when something waits that nobody took up (a run it paused, bugs whose fix can start, a ' +
      'queue that stands, issues in no section), gives the supervisor a turn of its own for it, once an hour at ' +
      'most. It sorts the open issues that are in no section, thirty a turn and every ten minutes until none is ' +
      'left; closed issues get their section by rule, with no model. What it then may do is what the switches ' +
      'below and its tools allow.',
  },
  {
    key: 'start_unasked',
    label: 'The supervisor starts work without your confirmation',
    says:
      'Off: a queue, an item, a run of a section or the plan of an Epic it wants to start waits in your inbox. On: ' +
      'it starts them, and tries a failed run again when it is fairly sure that helps. The money of the month, the runs at once and a queue that pauses after two failures in a ' +
      'row hold as they do for you. Work that is started spends.',
  },
  {
    key: 'bug_unasked',
    label: 'The supervisor opens bugs, and says type and severity, without your confirmation',
    says:
      'Off: a bug it wants to report, the type of an issue (bug or enhancement) and the severity of a bug wait in ' +
      'your inbox. On: it does so when it is sure. All three write to GitHub: the issue with the bug label, and a ' +
      'label. A bug that looks like one that is open still waits for you.',
  },
  {
    key: 'accept_unasked',
    label: 'Issues that arrive from GitHub are in the backlog without being accepted',
    says:
      'Off: an issue that arrives is proposed, and waits in your inbox as undecided. On: it is accepted as it ' +
      'arrives, and so are the ones that wait now, and what a flow proposed after its own review let it through ' +
      '(an enhancement the other subscription approved, a finding its verification confirmed). No model is asked, ' +
      'and nothing is written to GitHub.',
  },
  {
    key: 'close_unasked',
    label: 'What is finished is closed by the platform',
    says:
      'Off: a User Story that was delivered and an Epic whose stories are all closed wait for you. On: the ' +
      'platform closes them by rule, with no model: a User Story when every issue of it is closed as done and its ' +
      'delivery was shown, an Epic when every User Story of it is closed. An issue that is still open on GitHub ' +
      'although its pull request is merged is closed there, with a comment that names the pull request; and the ' +
      'supervisor closes an issue that is done when it is sure, after the platform read on GitHub that the pull ' +
      'request it names is merged. Nothing is closed as not planned, and each close is in the record.',
  },
  {
    key: 'set_aside_unasked',
    label: 'The supervisor closes issues that were overtaken or are duplicates',
    says:
      'Off: such a close waits in your inbox. On: when it is sure, the supervisor closes an issue that asks for ' +
      'something decided against or no longer there, or that asks for the same as another open issue, which stays ' +
      'open. GitHub shows it as not planned, with the reason in a comment. Meant for a clean-up you asked for.',
  },
] as const;
type AutonomyKey = (typeof AUTONOMY)[number]['key'];
type Autonomy = Record<AutonomyKey, boolean>;
const NONE: Autonomy = {
  work_unasked: false,
  start_unasked: false,
  bug_unasked: false,
  accept_unasked: false,
  close_unasked: false,
  set_aside_unasked: false,
};
const autonomyOf = (stored: WithoutAsking): Autonomy =>
  Object.fromEntries(AUTONOMY.map(({ key }) => [key, Boolean(stored[key])])) as Autonomy;

/** What the platform may do with a project's changes without asking: open the pull request
 * when the reader passed a change, and merge when GitHub's checks are green; and what the
 * supervisor may do in the project by itself. */
export function WithoutAskingCard({ project }: { project: string }) {
  const path = `projects/${encodeURIComponent(project)}/without-asking`;
  const settings = useResource<WithoutAsking>(apiUrl(path));
  const rule = useResource<MergeRule>(apiUrl(`projects/${encodeURIComponent(project)}/merge-rule`));
  const stored = settings.data;
  const [publish, setPublish] = useState(false);
  const [merge, setMerge] = useState(false);
  const [amend, setAmend] = useState(false);
  const [follow, setFollow] = useState(false);
  const [own, setOwn] = useState<Autonomy>(NONE);
  const [password, setPassword] = useState('');
  useEffect(() => {
    if (!stored) return;
    setPublish(stored.publish_unasked);
    setMerge(stored.merge_unasked);
    setAmend(Boolean(stored.amend_unasked));
    setFollow(Boolean(stored.follow_unasked));
    setOwn(autonomyOf(stored));
  }, [stored]);
  const save = useSubmit(
    () =>
      postJson(path, {
        publish_unasked: publish,
        merge_unasked: merge,
        amend_unasked: amend,
        follow_unasked: follow,
        ...own,
        current_password: password,
      }),
    () => {
      setPassword('');
      settings.reload();
    },
  );
  const changed =
    Boolean(stored) &&
    (publish !== stored?.publish_unasked ||
      merge !== stored?.merge_unasked ||
      amend !== Boolean(stored?.amend_unasked) ||
      follow !== Boolean(stored?.follow_unasked) ||
      AUTONOMY.some(({ key }) => own[key] !== Boolean(stored?.[key])));
  const byItself = Boolean(stored) && AUTONOMY.some(({ key }) => Boolean(stored?.[key]));
  const asks =
    stored &&
    !stored.publish_unasked &&
    !stored.merge_unasked &&
    !stored.amend_unasked &&
    !stored.follow_unasked &&
    !byItself;
  // Merging what is green is what the platform does unless it is turned off: no warning.
  const mergesOnly =
    stored &&
    stored.merge_unasked &&
    !stored.publish_unasked &&
    !stored.amend_unasked &&
    !stored.follow_unasked &&
    !byItself;
  const everything = publish && merge && amend && follow && AUTONOMY.every(({ key }) => own[key]);
  return (
    <Card>
      <CardHeader>
        <CardTitle>Without asking you</CardTitle>
        <div className="ml-auto flex items-center gap-2">
          {stored ? (
            <Badge tone={asks || mergesOnly ? 'neutral' : 'warning'} size="sm">
              {asks
                ? 'You are asked every time'
                : mergesOnly
                  ? 'Merges what is green, asks for the rest'
                  : 'More goes without asking'}
            </Badge>
          ) : null}
        </div>
      </CardHeader>
      <CardBody className="grid gap-4">
        <p className="text-[13px] text-muted-foreground">
          What the platform may do with a change of this project by itself. It holds for the flows that fix a bug or
          deliver an issue. Whatever is set here, every change is read by an agent of the other subscription, its tests
          are compared with before the change and it is scanned for secrets before it is published; GitHub’s checks on
          the pull request are followed, and what is red is repaired on the same pull request.
        </p>
        <LoadError resource={settings} />
        {save.problem ? <Alert tone="destructive" title={save.problem} /> : null}
        <div className="grid gap-3">
          <Switch
            label="Open the pull request when the reader has passed the change"
            checked={publish}
            onCheckedChange={setPublish}
          />
          <p className="-mt-2 text-[12px] text-muted-foreground">
            Off: the run waits and you publish the change or discard it. On: you are still asked about a change that
            came to the decision in doubt.
          </p>
          <Switch label="Merge the pull request when GitHub’s checks are green" checked={merge} onCheckedChange={setMerge} />
          <p className="-mt-2 text-[12px] text-muted-foreground">
            On, unless you turn it off: the platform merges, and only what is green at that moment. The checks are read
            again right before the merge; what is red is repaired on the same pull request first. A pull request GitHub
            ran no checks on, one a person asked to be changed on GitHub, a draft and one that conflicts wait for your
            word all the same. Off: the run waits once the checks are green and you merge it from the run&rsquo;s page
            or leave it open. Either way, do not merge a pull request of the platform by hand on GitHub.
          </p>
          {rule.data ? (
            <Alert
              id="merge-rule"
              tone={rule.data.requires === false ? 'warning' : 'info'}
              title={rule.data.requires === false ? 'A merge by hand is not stopped by GitHub' : `On GitHub: ${rule.data.branch}`}
            >
              {rule.data.said}
            </Alert>
          ) : null}
          <Switch
            label="The supervisor may change which steps a run takes"
            checked={amend}
            onCheckedChange={setAmend}
          />
          <p className="-mt-2 text-[12px] text-muted-foreground">
            Off: when the supervisor wants a step of one run passed, a task put before another or the run sent back, it
            asks you. On: it does so itself. Either way the run&rsquo;s flow with the change is checked like a flow that
            is saved, and what would let a change go unread, untested, unscanned or undecided is refused.
          </p>
          <Switch
            label="Take a run up again when its pull request is left without one"
            checked={follow}
            onCheckedChange={setFollow}
          />
          <p className="-mt-2 text-[12px] text-muted-foreground">
            Off: a run that failed after it opened a pull request stays ended until you take it up from its page.
            On: every ten minutes the platform looks at such pull requests and takes the run up at its pull request:
            a check GitHub cancelled is started again, what is green is merged, what is red is repaired while the run
            has repairs left, and a pull request somebody merged is followed to staging. Twice at most for a run by
            itself, then it is in your inbox. A repair that follows is an agent&rsquo;s work and spends.
          </p>
        </div>
        <div className="grid gap-3 border-t border-border pt-4" id="by-itself">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-[13px] font-semibold">The supervisor, by itself</h3>
            <Button
              variant="secondary"
              size="sm"
              className="ml-auto"
              disabled={everything}
              onClick={() => {
                setPublish(true);
                setMerge(true);
                setAmend(true);
                setFollow(true);
                setOwn(Object.fromEntries(AUTONOMY.map(({ key }) => [key, true])) as Autonomy);
              }}
            >
              Turn everything on
            </Button>
          </div>
          <p className="text-[13px] text-muted-foreground">
            What the supervisor may do in this project without your word. Each switch lifts one confirmation. The
            limits stay: the money of the month, a queue that pauses when two of its items fail in a row, a merge only
            when the checks are green, and the record of everything it did, which the daily digest sums up.
          </p>
          {AUTONOMY.map(({ key, label, says }) => (
            <div key={key} className="grid gap-1">
              <Switch
                label={label}
                checked={own[key]}
                onCheckedChange={(value) => setOwn((before) => ({ ...before, [key]: value }))}
              />
              <p className="text-[12px] text-muted-foreground">{says}</p>
            </div>
          ))}
        </div>
        <Field className="max-w-sm">
          <FieldLabel>Your password, to confirm</FieldLabel>
          <PasswordInput
            name="current_password"
            autoComplete="current-password"
            maxLength={128}
            value={password}
            onValueChange={setPassword}
          />
          <FieldDescription>
            It holds from the next decision on, also for runs under way.
            {stored?.changed_at ? ` Last changed ${new Date(stored.changed_at).toLocaleString()}.` : ''}
          </FieldDescription>
        </Field>
        <div className="flex flex-wrap gap-2">
          <Button loading={save.pending} disabled={!password || !changed} onClick={() => void save.submit()}>
            Save
          </Button>
        </div>
      </CardBody>
    </Card>
  );
}
