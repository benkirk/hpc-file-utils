"""The Manager (rank 0) hands directories and file batches to the workers until the walk is done.

Workers walk their own local stack of directories, depth-first, and talk to the Manager
only when it overflows, when it runs dry, or when the Manager asks them to share
(docs/walk-load-balancing.md, section 5).

Batches: the workers also turn a directory's names into batches, kept on the scanning
worker's own list and processed there, batches before directories (walksync: compare
batches, then directories, then copy batches; BaseWorker.next_batch()). Each tool has
its own kinds:
  walkstat   StatBatch(dirname, names, tail), the names still to stat (stat/worker.py)
  walktar    those too, whose stats fill FileBatch(paths, nbytes), archived into one tar
             each (tar/worker.py)
  walksync   CompareBatch, the names still to compare, and CopyBatch, what one group of
             rsyncs copies (sync/worker.py)
  walkfind   FindBatch, the matching names still to stat and list (find/worker.py)
  walkrm     RmBatch, the names still to unlink (rm/worker.py)
A batch leaves its worker only in a share_reply, and the Manager hands batches out before
directories (BatchQueue: walksync's copy batches last, costliest first). To the Manager
and to this argument, a batch is one unit of work: it reads nothing of one but an
optional 'cost'.

Seeded batches: walkrm --files-from walks nothing. Its work is a list, which rank 0 reads
and cuts into ListBatches (rm/listing.py) and puts in the Manager's queue before run()
(Tool.seed(), cli.py), with no directory at all. They are batches queued here like any a
share_reply brought, only earlier: before the first receive, so before any 'ready' could
be answered.

Messages (tags in protocol.py; 'payload' is the (items, bytes, queued, extra) tuple):

  worker -> manager
    ready        payload           "I hold nothing (no directory, no batch) and my last
                                   directory or batch is done, give me work". The worker
                                   then waits for the answer.
    dir_reply    (dirs, payload)   overflow: the oldest half of a stack that grew past
                                   --local-queue-max.
    share_reply  (dirs, batches, payload)
                                   the answer to a 'share': the oldest half of the
                                   stack and of the closed batches (rounded up), either
                                   possibly empty.
    progress     payload           running counts, every PROGRESS_INCREMENT entries of
                                   a huge directory, or --progress seconds between ones.
  manager -> worker
    execute      (dirs, batches)   the answer to a 'ready': one batch if the Manager
                                   holds any, otherwise directories to walk (at most
                                   --dirs-per-dispatch)
    terminate    None              the answer to a 'ready': the walk is done
    share        None              sent to a busy worker while the Manager holds idle
                                   'ready's and no work; answered with a
                                   share_reply at the worker's next look (every
                                   directory or batch, every 1,000 entries of a big
                                   directory and between a batch's files), or
                                   not at all if the worker goes idle first: its 'ready'
                                   cancels the request

How the Manager decides the walk is done:

  1. A worker is idle only while the Manager holds its 'ready' unanswered. A worker
     sends 'ready' only when its local stack is empty, it holds no batch (none closed,
     and the open one, if any, has been closed and processed), and its last directory
     or batch is done; process_batch() runs on the worker's main thread, the only one
     that talks to MPI (a tool's stat or reader threads are joined inside it), so done
     means returned. It then waits for the answer, so it cannot send anything else.
  2. The Manager receives with ANY_SOURCE and ANY_TAG, so every message matches the
     same receive and it gets each worker's messages in the order they were sent
     (MPI's non-overtaking rule applies to messages from one sender that match the
     same receive). When it gets a worker's 'ready', it has already received every
     dir_reply and share_reply that worker sent before it, and so every batch: batches
     reach the Manager only inside a share_reply (or are seeded before its first
     receive), and a worker only inside an execute,
     the answer to a 'ready'. (The old loop probed each tag separately,
     so it could see a 'ready' before the dir_reply sent just ahead of it, decide
     everyone was idle, and lose or hang on that dir_reply.)
  3. So: no directories and no batches queued here, and every worker idle, means no
     directory or batch is queued, in flight, being scanned or being processed
     anywhere. The Manager answers each held 'ready' with 'terminate'.

Processing a batch creates no directories. It may create batches (walktar's stat batches
and walksync's compare batches close file batches), but only on the worker processing it, which keeps them on
its own list and processes them (point 1) before its next 'ready'. A 'share' never
carries work, so it cannot upset this either. A worker that receives one while
it waits for the answer to its 'ready' ignores it (its wait is a receive from rank 0
with ANY_TAG, so it also gets the share before any execute or terminate sent after
it; it holds no batch either, so nothing is kept back), and the Manager forgets the
request when that 'ready' arrives. The Manager has at
most one unanswered 'share' per worker, and never sends one to a worker whose 'ready'
it holds.

Fairness: MPI promises no order between senders, but the Manager takes every message
as it comes, whatever its tag, and each costs it microseconds, so a busy worker's
dir_reply/progress messages delay a 'ready' only briefly. (One blocking receive per
message replaced a pass that probed every worker in turn: at 384 ranks over 4 nodes
those probes kept the Manager busy and made workers wait; see docs/walk-changelog.md.)
"""

import heapq
from collections import deque
from dataclasses import dataclass

from hpc_file_utils.walk.common.formatting import format_number
from hpc_file_utils.walk.common.mpiclass import MPIClass
from hpc_file_utils.walk.common.protocol import Tag
from hpc_file_utils.walk.common.progress import ProgressTally, progress_line, written_status

class BatchQueue:
    """The batches waiting here for a worker, in the order they are handed out.

    A batch with a 'cost' (walksync's copy batches: sync/worker.py) leaves costliest
    first, so the longest work starts first and does not become the run's tail. Any other
    batch (stat, compare, tar, find, rm) leaves in arrival order, and before every costed
    one: those are the walk, or sized alike.
    """

    def __init__(self):
        self.fifo = deque()
        self.costed = []                      # a heap of (-cost, arrival number, batch)
        self.arrivals = 0

    def __len__(self):
        return len(self.fifo) + len(self.costed)

    def extend(self, batches):
        for batch in batches:
            cost = getattr(batch, 'cost', None)
            if cost is None:
                self.fifo.append(batch)
            else:
                self.arrivals += 1
                heapq.heappush(self.costed, (-cost, self.arrivals, batch))

    def pop(self):
        if self.fifo:
            return self.fifo.popleft()
        return heapq.heappop(self.costed)[2]


def _ms(seconds):
    return f'{1e3 * seconds:.3f} ms'


@dataclass
class Counters:
    """The Manager's counters: where its directories and batches came from and went
    (printed after every walk) and, with --verbose, how busy it was."""
    nsends: int = 0
    nrecvs: int = 0
    ndispatches: int = 0          # 'execute' messages
    ndirs_overflow: int = 0       # directories received as overflow (dir_reply)
    ndirs_shared: int = 0         # ... in share_reply
    nshares: int = 0              # 'share' requests sent
    nshares_empty: int = 0        # ... answered with no directories (nor batches)
    nbatches_shared: int = 0      # batches received in share_reply
    nbatch_dispatches: int = 0    # ... handed out, one per 'execute'
    maxnumdirs: int = 0           # most directories queued here at once
    last_written: int = 0         # bytes written at the last progress line (rate 'now')
    # instrumentation (--verbose)
    wait_time: float = 0.0        # blocked in recv, waiting for any message
    busy_time: float = 0.0        # handling messages and answering 'ready's
    max_handle_time: float = 0.0
    sum_ready_wait: float = 0.0   # how long each 'ready' was held before its 'execute'
    max_ready_wait: float = 0.0
    max_terminate_wait: float = 0.0


class Manager(MPIClass):

    def __init__(self,options=None):
        super().__init__(options)
        MPI = self.MPI
        self.c = Counters()
        self.dirs = list(self.options.dirs)           # directories waiting for a worker
        self.batches = BatchQueue()                    # batches waiting for a worker
        self.nworkers = self.nranks - 1
        self.idle = deque()                            # (rank, when) of each 'ready' we hold, unanswered
        self.idle_set = set()                          # ... just the ranks
        self.share_pending = set()                     # workers with an unanswered 'share'
        self.progress = ProgressTally(self.nranks)
        self.progress_time = self.start_time = MPI.Wtime()
        self.walk_elapsed = 0.0
        self.verb = self.options.verb                  # 'wrote' or 'copied', for the progress line's rate
        self.rmdir_seconds = 0.0                       # walkrm: its rmdir pass's time (RmTool.finish())

    def finished(self):
        """Nothing queued here and every worker idle: nothing left anywhere (see module doc)."""
        return not self.dirs and not self.batches and len(self.idle) == self.nworkers

    def update_progress(self, rank, payload):
        """payload: the (items, bytes, queued, extra) every worker message carries (protocol.py)."""
        self.progress.update(rank, payload)

    def written(self):
        """(bytes, files, archives) written so far (walksync: bytes, entries, rsync batches
        copied), summed over the workers' 'extra' payloads; None when no worker sends one
        (a tool that writes nothing)."""
        extras = [e for e in self.progress.extra if e is not None]
        if not extras:
            return None
        return tuple(sum(col) for col in zip(*extras))

    def progress_extra_status(self, elapsed, interval=None):
        """Text appended to the progress line: tools that write (walktar, walksync) report bytes
        written and the rate, now (over 'interval', since the last line) and on average.
        Without 'interval', the final line: the totals only."""
        written = self.written()
        if written is None:
            return ''
        nbytes = written[0]
        if interval is None:
            return written_status(nbytes, elapsed, verb=self.verb)
        status = written_status(nbytes, elapsed, nbytes - self.c.last_written, interval, len(self.batches), self.verb)
        self.c.last_written = nbytes
        return status

    def report_progress(self, forceprint=False):
        curtime = self.MPI.Wtime()
        deltaprog = (curtime - self.progress_time)

        if not forceprint:
            if deltaprog < self.options.progress:
                return

        self.progress_time = curtime
        status = progress_line(self.progress.total_items, self.progress.total_bytes,
                               curtime - self.start_time)
        status += self.progress_extra_status(curtime - self.start_time,
                                             None if forceprint else deltaprog)

        if not forceprint:
            status += (f' [dirlen={format_number(len(self.dirs))}, queued={format_number(self.progress.total_queued)}, '
                       f'idle={len(self.idle)}, sends={format_number(self.c.nsends)}, recvs={format_number(self.c.nrecvs)}, '
                       f'shares={format_number(self.c.nshares)}]')

        print(status, flush=True)

    def handle(self, rank, tag, msg):
        """Act on one message from worker 'rank'."""
        if tag == Tag.DIR_REPLY:
            # overflow from a full local stack; the worker is still busy
            dirs, payload = msg
            self.update_progress(rank, payload)
            self.dirs.extend(dirs)
            self.c.ndirs_overflow += len(dirs)
            self.c.maxnumdirs = max(self.c.maxnumdirs, len(self.dirs))

        elif tag == Tag.SHARE_REPLY:
            # the answer to our 'share'; the worker is still busy
            dirs, batches, payload = msg
            self.update_progress(rank, payload)
            self.share_pending.discard(rank)
            self.dirs.extend(dirs)
            self.batches.extend(batches)
            self.c.ndirs_shared += len(dirs)
            self.c.nbatches_shared += len(batches)
            if not dirs and not batches:
                self.c.nshares_empty += 1
            self.c.maxnumdirs = max(self.c.maxnumdirs, len(self.dirs))

        elif tag == Tag.PROGRESS:
            self.update_progress(rank, msg)

        elif tag == Tag.READY:
            # its stack is empty and it waits for our answer; a 'share' we sent it will
            # be ignored there, so forget it
            self.update_progress(rank, msg)
            self.share_pending.discard(rank)
            self.idle.append((rank, self.MPI.Wtime()))
            self.idle_set.add(rank)

        else:
            raise RuntimeError(f'Manager: unexpected tag {tag} from rank {rank}')

    def dispatch(self):
        """Answer idle workers' 'ready' with work, while we have both.

        Batches first, one per worker: a batch is already sized as a unit of work, and
        handing one worker several would rebuild the tail. Then directories, up to
        --dirs-per-dispatch each, fewer when there are not enough to go round the idle
        workers. Last, the batches with a cost (walksync's copies; BatchQueue), costliest
        first: they wait for the walk, which finds the rest of them.
        """
        while (self.batches or self.dirs) and self.idle:
            if self.batches.fifo or (self.batches and not self.dirs):
                give = ([], [self.batches.pop()])
                self.c.nbatch_dispatches += 1
            else:
                n = max(1, min(self.options.dirs_per_dispatch, len(self.dirs) // len(self.idle)))
                give = (self.dirs[-n:], [])
                del self.dirs[-n:]
            rank, when = self.idle.popleft()
            self.idle_set.discard(rank)
            self.comm.send(give, dest=rank, tag=Tag.EXECUTE); self.c.nsends += 1
            self.c.ndispatches += 1
            wait = self.MPI.Wtime() - when
            self.c.sum_ready_wait += wait
            self.c.max_ready_wait = max(self.c.max_ready_wait, wait)

    def request_shares(self):
        """Idle workers and nothing to give them: ask busy workers to share their stacks.

        At most one unanswered 'share' per idle worker, sent to the busy workers that
        last reported the longest stacks. Workers whose last report was an empty stack
        are asked too (it may have grown since), but after the others.
        """
        want = len(self.idle) - len(self.share_pending)
        if want <= 0 or self.dirs or self.batches:
            return
        candidates = [r for r in range(1, self.nranks)
                      if r not in self.idle_set and r not in self.share_pending]
        queued = self.progress.queued
        for rank in heapq.nlargest(want, candidates, key=lambda r: queued[r]):
            self.comm.send(None, dest=rank, tag=Tag.SHARE); self.c.nsends += 1
            self.share_pending.add(rank)
            self.c.nshares += 1

    def run(self):
        Wtime = self.MPI.Wtime

        self.comm.Barrier()
        self.progress_time = self.start_time = Wtime()   # the walk starts now

        # one blocking receive per message, from any worker, any tag (see module doc)
        status = self.MPI.Status()
        ANY_SOURCE, ANY_TAG = self.MPI.ANY_SOURCE, self.MPI.ANY_TAG
        while not self.finished():
            self.report_progress()
            t0 = Wtime()
            msg = self.comm.recv(source=ANY_SOURCE, tag=ANY_TAG, status=status); self.c.nrecvs += 1
            t1 = Wtime()
            self.handle(status.Get_source(), status.Get_tag(), msg)
            self.dispatch()
            if self.idle and not self.dirs and not self.batches:
                self.request_shares()
            t2 = Wtime()
            self.c.wait_time += t1 - t0
            self.c.busy_time += t2 - t1
            self.c.max_handle_time = max(self.c.max_handle_time, t2 - t1)

        self.walk_elapsed = Wtime() - self.start_time

        # every worker is waiting on its 'ready': answer each with 'terminate'
        print(f'  --> Progress loop completed ({format_number(self.c.nsends)} sends / {format_number(self.c.nrecvs)} recvs)')
        print(f'  --> Maximum # of dirs at once on manager: {format_number(self.c.maxnumdirs)}')
        print(f'  --> Dispatches: {format_number(self.c.ndispatches)}; directories received as overflow: '
              f'{format_number(self.c.ndirs_overflow)}, shared: {format_number(self.c.ndirs_shared)} '
              f'({format_number(self.c.nshares)} share requests, {format_number(self.c.nshares_empty)} answered empty)')
        if self.c.nbatches_shared or self.c.nbatch_dispatches:
            print(f'  --> Batches: {format_number(self.c.nbatches_shared)} received in share replies, '
                  f'{format_number(self.c.nbatch_dispatches)} handed out')
        if self.options.verbose:
            self.print_counters()
        print('  --> Finished dispatch, Terminating ranks')
        while self.idle:
            rank, when = self.idle.popleft()
            self.idle_set.discard(rank)
            self.comm.send(None, dest=rank, tag=Tag.TERMINATE); self.c.nsends += 1
            self.c.max_terminate_wait = max(self.c.max_terminate_wait, Wtime() - when)
        if self.options.verbose:
            print(f'  --> Manager ready -> terminate: the first idle worker waited {self.c.max_terminate_wait:.2f} s for the end')

        # OK, messages sent, report final progress
        self.report_progress(forceprint=True)

    def print_counters(self):
        """The Manager's load: how busy it was, and how long it held each 'ready'."""
        loop_time = self.c.wait_time + self.c.busy_time
        print(f'  --> Manager messages: {format_number(self.c.nrecvs)}; '
              f'handling {_ms(self.c.busy_time / max(self.c.nrecvs, 1))} mean, {_ms(self.c.max_handle_time)} max per message')
        print(f'  --> Manager blocked in recv: {self.c.wait_time:.2f} s of {loop_time:.2f} s in the loop '
              f'({100 * self.c.wait_time / loop_time if loop_time else 0:.1f}%)')
        print(f'  --> Manager ready -> execute: {format_number(self.c.ndispatches)} answered, '
              f'held {_ms(self.c.sum_ready_wait / max(self.c.ndispatches, 1))} mean, {_ms(self.c.max_ready_wait)} max '
              '(includes waiting for work)', flush=True)
