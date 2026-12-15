"""Single behaviours of the kernel model, seen through small C programs."""
import pytest

from rehearse.explore import Fixed, Program, Random, Scenario, explore, run

HEAD = """
#include <errno.h>
#include <pthread.h>
#include <semaphore.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>
#include <sys/neutrino.h>
static void ms(int n) { struct timespec t = { 0, n * 1000000L }; nanosleep(&t, NULL); }
static pthread_t go(void *(*f)(void *), long a) { pthread_t t; pthread_create(&t, NULL, f, (void *)a); return t; }
"""


@pytest.fixture
def program(cc):
    return lambda body: Scenario([Program(cc(HEAD + body))])


def once(sc, ncpu=1):
    o = run(sc, Fixed({}), ncpu)
    assert o.kind in ("ok", "idle") and not o.errors, (o.kind, o.errors, o.stuck)
    return o.output["prog"].decode()


def every_way(sc, n=60):
    return {(o.kind, o.output["prog"].decode()) for o in
            (run(sc, Random(i), 1 + i % 3) for i in range(n))}


def test_rwlock_shares_readers_and_excludes_writers(program):
    sc = program("""
static pthread_rwlock_t l = PTHREAD_RWLOCK_INITIALIZER;
static volatile int readers, most, writing, bad;
static void *rd(void *a) { pthread_rwlock_rdlock(&l); if (writing) bad = 1;
  if (++readers > most) most = readers; ms(2); readers--; pthread_rwlock_unlock(&l); return 0; }
static void *wr(void *a) { pthread_rwlock_wrlock(&l); if (readers || writing) bad = 1;
  writing = 1; ms(2); writing = 0; pthread_rwlock_unlock(&l); return 0; }
int main(void) { pthread_t t[4] = { go(rd, 0), go(rd, 0), go(wr, 0), go(rd, 0) };
  for (int i = 0; i < 4; i++) pthread_join(t[i], 0);
  printf("bad %d most>=2 %d\\n", bad, most >= 2); return 0; }""")
    assert once(sc) == "bad 0 most>=2 1\n"
    assert all(k == "ok" and "bad 0" in out for k, out in every_way(sc))


def test_rwlock_upgrade_deadlocks(program):
    rep = explore(program("""
static pthread_rwlock_t l = PTHREAD_RWLOCK_INITIALIZER;
static void *up(void *a) { pthread_rwlock_rdlock(&l); ms(1); pthread_rwlock_wrlock(&l);
  pthread_rwlock_unlock(&l); return 0; }
int main(void) { pthread_t a = go(up, 0), b = go(up, 0); pthread_join(a, 0); pthread_join(b, 0); return 0; }
"""), runs=50)
    assert rep.failure and rep.failure.kind == "deadlock"


def test_barrier_releases_all_and_elects_one(program):
    sc = program("""
static pthread_barrier_t b; static int serial, n;
static pthread_mutex_t m = PTHREAD_MUTEX_INITIALIZER;
static void *w(void *a) { int r = pthread_barrier_wait(&b); pthread_mutex_lock(&m); n++;
  serial += r == PTHREAD_BARRIER_SERIAL_THREAD; pthread_mutex_unlock(&m); return 0; }
int main(void) { pthread_barrier_init(&b, NULL, 3); pthread_t t[3];
  for (int i = 0; i < 3; i++) t[i] = go(w, 0);
  for (int i = 0; i < 3; i++) pthread_join(t[i], 0);
  printf("%d %d\\n", n, serial); return 0; }""")
    assert every_way(sc, 30) == {("ok", "3 1\n")}


def test_barrier_with_a_missing_thread_is_reported(program):
    rep = explore(program("""
static pthread_barrier_t b;
int main(void) { pthread_barrier_init(&b, NULL, 2); pthread_barrier_wait(&b); return 0; }"""), runs=5)
    assert rep.failure and rep.failure.kind in ("hang", "deadlock")


def test_once_runs_once(program):
    sc = program("""
static pthread_once_t o = PTHREAD_ONCE_INIT; static int n;
static void init(void) { ms(1); n++; }
static void *w(void *a) { pthread_once(&o, init); if (!n) puts("too early"); return 0; }
int main(void) { pthread_t a = go(w, 0), b = go(w, 0); pthread_join(a, 0); pthread_join(b, 0);
  printf("%d\\n", n); return 0; }""")
    assert every_way(sc, 30) == {("ok", "1\n")}


def test_thread_results_and_detach(program):
    assert once(program("""
static void *f(void *a) { return (void *)((long)a * 2); }
static void *g(void *a) { pthread_exit((void *)7L); }
int main(void) { void *r, *s; pthread_join(go(f, 21), &r); pthread_join(go(g, 0), &s);
  pthread_t d = go(f, 1); pthread_detach(d); ms(1);
  printf("%ld %ld %d\\n", (long)r, (long)s, pthread_join(d, 0) != 0); return 0; }""")) == "42 7 1\n"


def test_priority_decides_who_runs_on_one_cpu(program):
    sc = program("""
static int log_[2], n; static sem_t s;
static void *w(void *a) { sem_wait(&s); log_[n++] = (int)(long)a; return 0; }
int main(void) { pthread_t t[2]; sem_init(&s, 0, 0);
  for (int i = 0; i < 2; i++) { t[i] = go(w, i); pthread_setschedprio(t[i], i ? 25 : 12); }
  ms(1); pthread_setschedprio(pthread_self(), 40); sem_post(&s); sem_post(&s);
  pthread_join(t[0], 0); pthread_join(t[1], 0); printf("%d%d\\n", log_[0], log_[1]); return 0; }""")
    assert {out for _, out in (("", run(sc, Random(i), 1).output["prog"]) for i in range(30))} == {b"10\n"}


def test_timed_waits_give_up_on_time(program):
    out = once(program("""
static int64_t now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t);
  return t.tv_sec * 1000000000LL + t.tv_nsec; }
int main(void) { sem_t s; sem_init(&s, 0, 0); struct timespec t; int64_t a = now();
  clock_gettime(CLOCK_REALTIME, &t); t.tv_sec += 1;
  int r = sem_timedwait(&s, &t); int e = errno; int64_t d = now() - a;
  printf("%d %d %d\\n", r, e == ETIMEDOUT, d >= 999000000 && d < 1010000000); return 0; }"""))
    assert out == "-1 1 1\n"


def test_owner_that_exits_with_a_mutex_is_reported(program):
    rep = explore(program("""
static pthread_mutex_t m = PTHREAD_MUTEX_INITIALIZER;
static void *f(void *a) { pthread_mutex_lock(&m); return 0; }
int main(void) { pthread_join(go(f, 0), 0); pthread_mutex_lock(&m); return 0; }"""), runs=5)
    f = rep.failure
    assert f and (f.kind in ("deadlock", "hang") or f.errors[0]["rule"] == "mutex-owner-died")


def test_crash_is_located(program):
    rep = explore(program("int main(void) { int *p = 0; return *(volatile int *)p; }"), runs=2)
    e = rep.failure.errors[0]
    assert e["rule"] == "crash" and rep.failure.exit_codes["prog"] == 139


def test_server_death_wakes_its_clients(program):
    assert once(program("""
static int ch;
static void *srv(void *a) { int b; MsgReceive(ch, &b, sizeof b, 0); ChannelDestroy(ch); return 0; }
int main(void) { ch = ChannelCreate(_NTO_CHF_PRIVATE);
  int co = ConnectAttach(0, 0, ch, _NTO_SIDE_CHANNEL, 0), x = 1; pthread_t t = go(srv, 0);
  int r = MsgSend(co, &x, sizeof x, &x, sizeof x); printf("%d %d\\n", r, errno == ESRCH);
  pthread_join(t, 0); return 0; }""")) == "-1 1\n"


def test_two_clients_are_served_by_priority(program):
    assert once(program("""
static int ch, co;
static void *cl(void *a) { int x = (int)(long)a;
  pthread_setschedprio(pthread_self(), x); MsgSend(co, &x, sizeof x, 0, 0); return 0; }
int main(void) { ch = ChannelCreate(_NTO_CHF_PRIVATE); co = ConnectAttach(0, 0, ch, _NTO_SIDE_CHANNEL, 0);
  pthread_t a = go(cl, 11), b = go(cl, 19), c = go(cl, 15); ms(1);
  for (int i = 0; i < 3; i++) { int x; rcvid_t r = MsgReceive(ch, &x, sizeof x, 0);
    printf("%d ", x); MsgReply(r, 0, 0, 0); }
  pthread_join(a, 0); pthread_join(b, 0); pthread_join(c, 0); return 0; }""")) == "19 15 11 "


def test_pulse_carries_its_priority_to_the_receiver(program):
    """The thread that receives a pulse runs at the pulse's priority."""
    assert once(program("""
static int ch, seen;
static void *srv(void *a) { struct _pulse p; int pol; struct sched_param s;
  MsgReceive(ch, &p, sizeof p, 0); pthread_getschedparam(pthread_self(), &pol, &s);
  printf("%d ", s.sched_curpriority); seen = 1;
  ms(2); MsgReceive(ch, &p, sizeof p, 0); pthread_getschedparam(pthread_self(), &pol, &s);
  printf("%d\\n", s.sched_curpriority); return 0; }
int main(void) { ch = ChannelCreate(_NTO_CHF_PRIVATE); int co = ConnectAttach(0, 0, ch, _NTO_SIDE_CHANNEL, 0);
  pthread_t t = go(srv, 0); ms(1); MsgSendPulse(co, 22, _PULSE_CODE_MINAVAIL, 0);
  ms(1); MsgSendPulse(co, 17, _PULSE_CODE_MINAVAIL, 0); pthread_join(t, 0); return 0; }""")) == "22 17\n"


def test_timed_lock_gives_up(program):
    assert once(program("""
static pthread_mutex_t m = PTHREAD_MUTEX_INITIALIZER;
static void *f(void *a) { struct timespec t; clock_gettime(CLOCK_REALTIME, &t); t.tv_sec += 1;
  return (void *)(long)(pthread_mutex_timedlock(&m, &t) == ETIMEDOUT); }
int main(void) { void *r; pthread_mutex_lock(&m); pthread_join(go(f, 0), &r); pthread_mutex_unlock(&m);
  printf("%ld\\n", (long)r); return 0; }""")) == "1\n"


def test_thread_specific_data(program):
    sc = program("""
static pthread_key_t a, b; static int freed;
static void fin(void *p) { freed += (int)(long)p; }
static void *f(void *x) { pthread_setspecific(a, x); pthread_setspecific(b, (void *)50L); ms(1);
  return (void *)((long)pthread_getspecific(a) * 100 + (long)pthread_getspecific(b)); }
int main(void) { void *p, *q; pthread_key_create(&a, fin); pthread_key_create(&b, NULL);
  pthread_t s = go(f, 1), t = go(f, 2); pthread_join(s, &p); pthread_join(t, &q);
  printf("%ld %ld %d %d\\n", (long)p, (long)q, freed, pthread_getspecific(a) == NULL); return 0; }""")
    assert every_way(sc, 20) == {("ok", "150 250 3 1\n")}


def test_race_start_is_off_by_default_and_changes_the_order(cc):
    """By default a client starts after the server has published its name."""
    from conftest import ROOT
    d = ROOT / "examples" / "02_two_processes"
    progs = [Program(cc(d / f"{n}.c", "x86_64", "-DFIXED")) for n in ("display", "map")]
    late = run(Scenario(progs), Fixed({}), 1)
    assert late.exit_codes["display"] == 1  # nobody to talk to yet
    racing = Scenario(progs, race_start=True)
    assert {run(racing, Random(i), 2).exit_codes["display"] for i in range(40)} == {0, 1}
