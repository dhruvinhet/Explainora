# Huse/Explainora project-linked DSA workbook

These are interview exercises inspired by code paths, not claims that the production code uses every algorithm below. For each, think from the input/output contract to a brute force approach, then the better structure. Python snippets are independent. “Time” and “space” refer to the algorithm, excluding media encoding and network I/O.

## 1. Release scene segments in lesson order (`IncrementalVideoAssembler.add_scene`)

1. **Understand:** Finished `(id,path)` arrive out of order; emit only a contiguous prefix.
2. **Example:** Arrival 2,1,4,3 emits `[]`, `[1,2]`, `[]`, `[3,4]`.
3. **Brute force:** Sort all arrivals after each new scene.
4. **Brute complexity:** O(n² log n) across n arrivals.
5. **Observation:** Only the next expected ID matters.
6. **Better:** Buffer by ID, repeatedly remove the next expected ID.
7. **Structure:** Hash map for expected O(1) lookup.
8. **Logic:** Insert; while next exists, emit and increment.
9. **Dry run:** pending `{2}`; add 1 → pop 1 then 2; next=3.
10. **Code:**
   ```python
   def release(arrivals):
       pending, next_id, out = {}, 1, []  # Map gaps and track the lesson prefix.
       for scene_id, path in arrivals:  # Process each completion once.
           pending[scene_id] = path  # Keep out-of-order result.
           while next_id in pending:  # Flush only a continuous prefix.
               out.append((next_id, pending.pop(next_id)))  # Emit in order.
               next_id += 1  # Advance the required ID.
       return out  # Return safe playback order.
   ```
11. **Comments:** Each meaningful code line states its invariant or effect.
12. **Time:** Expected O(n); each ID is inserted/popped once.
13. **Space:** O(n) worst case pending gap.
14. **Edges:** Duplicate ID should be rejected or made idempotent; missing 1 blocks all.
15. **Alternative:** Min-heap O(n log n), useful if IDs need ordering beyond consecutive integers.
16. **Follow-up:** How do you persist `next_id` across worker restart?

## 2. Cumulative scene start offsets (`scene_offsets`)

1. **Understand:** Map durations to each scene's start time.
2. **Example:** `[4,6,3]` → `[0,4,10]`.
3. **Brute:** Sum all previous durations for each scene.
4. **Brute complexity:** O(n²) time, O(n) output.
5. **Observation:** Each start equals previous start plus previous duration.
6. **Better:** One prefix-sum pass.
7. **Structure:** Running scalar and output list.
8. **Logic:** Record accumulator, then add duration.
9. **Dry run:** acc 0→4→10→13; recorded 0,4,10.
10. **Code:**
   ```python
   def starts(durations):
       result, elapsed = [], 0.0  # Store starts and running time.
       for duration in durations:  # Visit each scene once.
           result.append(elapsed)  # Current scene starts now.
           elapsed += duration  # Move to next boundary.
       return result  # Return ordered offsets.
   ```
11. **Comments:** The code explains every state update.
12. **Time:** O(n).
13. **Space:** O(n) output, O(1) extra.
14. **Edges:** Reject negative/nonfinite durations; use integer samples to avoid float drift.
15. **Alternative:** Prefix-sum library routine.
16. **Follow-up:** Find scene at playback time with binary search over starts, O(log n).

## 3. Find scene at playback timestamp

1. **Understand:** Given sorted starts and time t, find active scene.
2. **Example:** starts `[0,4,10]`, t=8 → scene index 1.
3. **Brute:** Scan starts until next start exceeds t.
4. **Brute complexity:** O(n) per query.
5. **Observation:** Starts are sorted.
6. **Better:** Rightmost start `<= t` by binary search.
7. **Structure:** Sorted array.
8. **Logic:** Move left/right bounds around the condition.
9. **Dry run:** t=8 tests 4 then 10; answer 1.
10. **Code:**
   ```python
   from bisect import bisect_right  # Use library binary search.
   def scene_at(starts, t):
       if not starts or t < starts[0]:  # No valid scene yet.
           return None  # Signal outside timeline.
       return bisect_right(starts, t) - 1  # Last boundary at or before t.
   ```
11. **Comments:** Every meaningful line documents why.
12. **Time:** O(log n).
13. **Space:** O(1) beyond starts.
14. **Edges:** t beyond final duration needs explicit end check; equal boundary belongs to next scene.
15. **Alternative:** Two-pointer O(n+q) for monotonic playback queries.
16. **Follow-up:** How to update offsets if a prior scene's duration changes? Fenwick tree.

## 4. Deduplicate completed segment events

1. **Understand:** A callback may replay scene IDs; process each once.
2. **Example:** `[1,2,2,3]` → `[1,2,3]`.
3. **Brute:** Search output list before append.
4. **Brute complexity:** O(n²).
5. **Observation:** Need fast membership, not sorted order.
6. **Better:** Track seen IDs.
7. **Structure:** Hash set plus ordered list.
8. **Logic:** If unseen, add to set and output.
9. **Dry run:** Second `2` is already seen, skip.
10. **Code:**
   ```python
   def unique_events(ids):
       seen, result = set(), []  # Membership and arrival order.
       for scene_id in ids:  # Read each event once.
           if scene_id not in seen:  # Ignore replay.
               seen.add(scene_id)  # Mark committed.
               result.append(scene_id)  # Preserve first arrival.
       return result  # Idempotent event sequence.
   ```
11. **Comments:** Each code line describes its role.
12. **Time:** Expected O(n).
13. **Space:** O(n).
14. **Edges:** Same ID with different content requires checksum/conflict policy.
15. **Alternative:** Database unique constraint for durable idempotency.
16. **Follow-up:** How to make set checks atomic across workers?

## 5. Schedule TTS jobs with limited workers

1. **Understand:** Assign scene durations to k identical workers; estimate finishing time.
2. **Example:** tasks `[4,3,2]`, k=2 → worker loads 4 and 5, makespan 5.
3. **Brute:** Try every assignment to k workers.
4. **Brute complexity:** O(k^n).
5. **Observation:** Shortest available worker is a useful greedy choice.
6. **Better:** Min-heap of `(available_time,worker)`.
7. **Structure:** Binary heap.
8. **Logic:** Pop earliest worker, schedule task, push new finish.
9. **Dry run:** 4→worker0, 3→worker1, 2→worker1 at t=3, end=5.
10. **Code:**
   ```python
   import heapq  # Priority queue for earliest worker.
   def schedule(tasks, k):
       heap = [(0, worker) for worker in range(k)]  # All workers start free.
       heapq.heapify(heap)  # Build min-heap.
       for duration in tasks:  # Preserve chosen task order.
           ready, worker = heapq.heappop(heap)  # Get first available worker.
           heapq.heappush(heap, (ready + duration, worker))  # Record new finish.
       return max(time for time, _ in heap)  # Report makespan.
   ```
11. **Comments:** Every operational line explains scheduling.
12. **Time:** O(n log k).
13. **Space:** O(k).
14. **Edges:** k must be positive; task durations nonnegative; this greedy is not optimal for arbitrary order.
15. **Alternative:** Longest-processing-time first often improves makespan, but still approximate.
16. **Follow-up:** Add Piper model memory cap per host.

## 6. Choose required and optional narration beats (`compile_duration_first_plan`)

1. **Understand:** Keep required beats, fit optional beats under a word/time budget.
2. **Example:** required 4, optional `(3,5),(2,4)`, budget 6 → choose 2-point beat.
3. **Brute:** Enumerate every optional subset.
4. **Brute complexity:** O(2^b b).
5. **Observation:** If optimal quality matters, this is 0/1 knapsack after required cost.
6. **Better:** DP by remaining integer budget.
7. **Structure:** Array of best scores and chosen IDs.
8. **Logic:** For each optional beat, update budgets backward.
9. **Dry run:** Capacity 2 after required cost; 3-cost excluded, 2-cost selected.
10. **Code:**
   ```python
   def choose(optional, capacity):
       dp = [(0, []) for _ in range(capacity + 1)]  # Best score and IDs per budget.
       for beat_id, cost, value in optional:  # Consider each beat once.
           for budget in range(capacity, cost - 1, -1):  # Reverse prevents reuse.
               score, picked = dp[budget - cost]  # Candidate predecessor.
               if score + value > dp[budget][0]:  # Keep better explanation value.
                   dp[budget] = (score + value, picked + [beat_id])  # Save choice.
       return dp[capacity]  # Highest value within capacity.
   ```
11. **Comments:** Lines explain DP state and reverse traversal.
12. **Time:** O(b × capacity), plus list-copy cost in this simple teaching code.
13. **Space:** O(capacity × b) with copied paths; O(capacity) scores/backpointers in optimized form.
14. **Edges:** Required cost above budget is infeasible; zero-cost beat; duplicate IDs.
15. **Alternative:** Current code uses priority heuristic; faster, not globally optimal.
16. **Follow-up:** Why might pedagogical order override numeric score?

## 7. Allocate integer word budgets across scenes

1. **Understand:** Split W words nearly evenly among n scenes.
2. **Example:** W=10,n=3 → `[4,3,3]`.
3. **Brute:** Add one word round-robin W times.
4. **Brute complexity:** O(W).
5. **Observation:** Division gives base and remainder.
6. **Better:** Direct formula.
7. **Structure:** Array of n budgets.
8. **Logic:** Give base to all; first remainder scenes get one more.
9. **Dry run:** `divmod(10,3)=(3,1)`.
10. **Code:**
   ```python
   def word_budgets(words, scenes):
       if scenes <= 0:  # Division requires a positive scene count.
           raise ValueError("scenes")  # Reject invalid request.
       base, extra = divmod(words, scenes)  # Compute equal share and remainder.
       return [base + (index < extra) for index in range(scenes)]  # Place extras first.
   ```
11. **Comments:** Each line states its purpose.
12. **Time:** O(n).
13. **Space:** O(n) output.
14. **Edges:** W<n creates zero-word scenes; enforce a minimum or fewer scenes.
15. **Alternative:** Weighted largest-remainder allocation for importance scores.
16. **Follow-up:** Prove max difference between budgets is one.

## 8. Detect overlapping text rectangles (`freeform_repair`)

1. **Understand:** Find pairs of boxes that intersect.
2. **Example:** A `[0,0,2,2]`, B `[1,1,3,3]` intersect.
3. **Brute:** Test every pair.
4. **Brute complexity:** O(e²) time, O(1) extra.
5. **Observation:** Sort by left x; active boxes with right x before current left can be dropped.
6. **Better:** Sweep line; simple active list still worst O(e²), but avoids many comparisons on sparse scenes.
7. **Structure:** Sorted array and active list.
8. **Logic:** Expire old boxes; compare y intervals of active boxes.
9. **Dry run:** A remains active when B arrives at x=1; y intervals overlap.
10. **Code:**
   ```python
   def overlaps(boxes):
       active, pairs = [], []  # Keep x-overlapping predecessors.
       for box in sorted(boxes, key=lambda item: item[1][0]):  # Sweep by left x.
           name, (x1, y1, x2, y2) = box  # Unpack current rectangle.
           active = [old for old in active if old[1][2] > x1]  # Expire left boxes.
           for other, (_, oy1, _, oy2) in active:  # Test remaining y spans.
               if max(y1, oy1) < min(y2, oy2):  # Positive vertical overlap.
                   pairs.append((other, name))  # Record collision.
           active.append(box)  # Current may hit later boxes.
       return pairs  # Return candidate repairs.
   ```
11. **Comments:** The sweep invariant is on each line.
12. **Time:** O(e log e + e × active width), O(e²) worst case.
13. **Space:** O(e + collisions).
14. **Edges:** Touching edges are nonoverlap here; invalid box coordinates.
15. **Alternative:** Interval tree/spatial grid for many dense elements.
16. **Follow-up:** Preserve layer ordering so intentional overlays are excluded.

## 9. Match a visual object to previous scene (`continuity_engine`)

1. **Understand:** For each new object, pick best unused prior semantic match.
2. **Example:** Current “battery” matches previous “battery”, not “motor”.
3. **Brute:** Try every one-to-one permutation for global optimum.
4. **Brute complexity:** Factorial O(e!).
5. **Observation:** A similarity score makes greedy matching practical for small scenes.
6. **Better:** Compute candidate scores, sort high-first, take nonconflicting pairs.
7. **Structure:** Candidate list plus two sets.
8. **Logic:** Ignore below threshold; claim each side once.
9. **Dry run:** battery-battery score .9 claims both; battery-motor .2 skipped.
10. **Code:**
   ```python
   def greedy_match(candidates, threshold):
       used_new, used_old, result = set(), set(), []  # Track one-to-one claims.
       for score, new_id, old_id in sorted(candidates, reverse=True):  # Best first.
           if score < threshold or new_id in used_new or old_id in used_old:  # Invalid pair.
               continue  # Try next candidate.
           used_new.add(new_id); used_old.add(old_id)  # Reserve both objects.
           result.append((new_id, old_id))  # Keep continuity link.
       return result  # Greedy mapping.
   ```
11. **Comments:** Meaningful code lines specify constraints.
12. **Time:** O(e² log e) if all pairs are scored and sorted.
13. **Space:** O(e²) candidate pairs.
14. **Edges:** Equal scores/ties, false semantic synonyms, missing IDs.
15. **Alternative:** Hungarian assignment O(e³) for global max weight.
16. **Follow-up:** How to stop a false match propagating across many scenes?

## 10. Topological layout for a directed process diagram (`diagram_engine`)

1. **Understand:** Order nodes so prerequisite arrows generally point forward.
2. **Example:** A→B→C gives order A,B,C.
3. **Brute:** Try permutations, choose fewest backward edges.
4. **Brute complexity:** O(v! × edges).
5. **Observation:** For a DAG, indegree-zero nodes can start.
6. **Better:** Kahn topological sort.
7. **Structure:** Indegree map, adjacency list, queue.
8. **Logic:** Remove zero-indegree node, decrement successors.
9. **Dry run:** indegrees A0,B1,C1; pop A then B then C.
10. **Code:**
   ```python
   from collections import deque  # FIFO for ready nodes.
   def topo(nodes, edges):
       adj = {node: [] for node in nodes}  # Outgoing edges.
       indeg = {node: 0 for node in nodes}  # Incoming counts.
       for source, target in edges:  # Build graph.
           adj[source].append(target); indeg[target] += 1  # Store dependency.
       ready = deque(node for node in nodes if indeg[node] == 0)  # Initial roots.
       order = []  # Output ordering.
       while ready:  # Consume ready work.
           node = ready.popleft(); order.append(node)  # Place next node.
           for target in adj[node]:  # Release children.
               indeg[target] -= 1  # Remove one dependency.
               if indeg[target] == 0: ready.append(target)  # Child is ready.
       return order if len(order) == len(nodes) else None  # None signals cycle.
   ```
11. **Comments:** Each state and update is explained.
12. **Time:** O(v+edges).
13. **Space:** O(v+edges).
14. **Edges:** Cycles cannot be topologically ordered; disconnected nodes are valid.
15. **Alternative:** DFS postorder with cycle colors.
16. **Follow-up:** How to lay out cyclic process diagrams? Collapse strongly connected components.

## 11. Shortest visual connector path around boxes

1. **Understand:** Route an arrow from source to target without crossing obstacles.
2. **Example:** A box blocks a straight line; route around its top.
3. **Brute:** Enumerate all grid paths.
4. **Brute complexity:** Exponential in path length.
5. **Observation:** On an unweighted grid, BFS gives shortest steps.
6. **Better:** BFS through free cells.
7. **Structure:** Queue, visited set, parent map.
8. **Logic:** Explore neighbors, stop at target, backtrack parents.
9. **Dry run:** Blocked right neighbor sends wave upward/downward; first target visit is shortest.
10. **Code:**
   ```python
   from collections import deque  # FIFO ensures shortest steps.
   def route(start, goal, free, neighbors):
       queue, parent = deque([start]), {start: None}  # Seed search.
       while queue:  # Explore reachable cells.
           cell = queue.popleft()  # Earliest frontier cell.
           if cell == goal: break  # Shortest goal path found.
           for nxt in neighbors(cell):  # Inspect adjacent cells.
               if nxt in free and nxt not in parent:  # Legal unseen move.
                   parent[nxt] = cell; queue.append(nxt)  # Record and visit.
       if goal not in parent: return None  # No route exists.
       path, cell = [], goal  # Prepare backtrack.
       while cell is not None: path.append(cell); cell = parent[cell]  # Reverse parents.
       return path[::-1]  # Start-to-goal path.
   ```
11. **Comments:** Every operational line names its purpose.
12. **Time:** O(grid cells + grid edges).
13. **Space:** O(grid cells).
14. **Edges:** Start/goal blocked, no route, diagonal movement policy.
15. **Alternative:** A* with Manhattan heuristic for large grids.
16. **Follow-up:** How to keep connector paths visually smooth after BFS?

## 12. Detect repeated visual elements

1. **Understand:** Remove exact duplicate elements without deleting intentional overlays.
2. **Example:** Same text/id/position repeated twice → keep one.
3. **Brute:** Compare each new element with every saved element.
4. **Brute complexity:** O(e²).
5. **Observation:** Canonical element attributes can form a stable signature.
6. **Better:** Hash each canonical signature.
7. **Structure:** Set of immutable tuples.
8. **Logic:** Normalize relevant fields; preserve first instance.
9. **Dry run:** First key enters set, second identical key is skipped.
10. **Code:**
   ```python
   def dedupe(elements):
       seen, result = set(), []  # Track canonical identities and output.
       for element in elements:  # Preserve original order.
           key = tuple(sorted(element.items()))  # Teaching version: flat hashable fields.
           if key in seen: continue  # Skip identical duplicate.
           seen.add(key); result.append(element)  # Keep first occurrence.
       return result  # Stable unique elements.
   ```
11. **Comments:** Each line states the dedupe invariant.
12. **Time:** Expected O(e × fields log fields).
13. **Space:** O(e × fields).
14. **Edges:** Nested dict/list fields need JSON canonicalization; visually similar overlays may be intentional.
15. **Alternative:** Spatial approximate hashing for near duplicates.
16. **Follow-up:** Which fields should *not* be in signature, and why?

## 13. Estimate words in a duration using robust samples

1. **Understand:** Estimate speech seconds per word without one slow sample dominating.
2. **Example:** Ratios `.4,.4,.4,.9` → median `.4`.
3. **Brute:** Mean all ratios.
4. **Brute complexity:** O(n), but sensitive to outliers.
5. **Observation:** Median resists one extreme sample.
6. **Better:** Median ratio times target word count.
7. **Structure:** Sorted ratio list.
8. **Logic:** Filter invalid samples; sort; take middle.
9. **Dry run:** `.4,.4,.4,.9` → middle average `.4`.
10. **Code:**
   ```python
   from statistics import median  # Robust center estimator.
   def seconds_per_word(samples):
       ratios = [seconds / words for words, seconds in samples if words > 0 and seconds > 0]  # Valid rates.
       if not ratios: return None  # Cold-start fallback needed.
       return median(ratios)  # Resist isolated outliers.
   ```
11. **Comments:** Every line explains selection and fallback.
12. **Time:** O(n log n) via median implementation.
13. **Space:** O(n).
14. **Edges:** Very short clips have overhead; separate voice profiles and intercept.
15. **Alternative:** Trimmed mean or robust regression.
16. **Follow-up:** Why must model/voice/speed changes invalidate old calibration?

## 14. Bound concurrency with a semaphore

1. **Understand:** Limit simultaneous visual calls to k.
2. **Example:** Five scenes, k=2 → at most two API calls at once.
3. **Brute:** Start all calls and hope the provider copes.
4. **Brute complexity:** Same total work, but unbounded resource and 429 risk.
5. **Observation:** Admission control is separate from task count.
6. **Better:** Semaphore around the actual call.
7. **Structure:** Counting semaphore.
8. **Logic:** Acquire, call, release even on exception.
9. **Dry run:** First two acquire; third waits until one exits.
10. **Code:**
   ```python
   from threading import Semaphore  # Bounded concurrent permits.
   gate = Semaphore(2)  # At most two provider calls.
   def guarded_call(fn, payload):
       with gate:  # Always release permit on exit.
           return fn(payload)  # Run one admitted request.
   ```
11. **Comments:** Meaningful lines state resource control.
12. **Time:** O(1) lock operations per call, plus call time.
13. **Space:** O(1) semaphore state.
14. **Edges:** Timeouts while waiting; deadlock if nested acquisition without capacity.
15. **Alternative:** Thread pool with max workers.
16. **Follow-up:** How to combine concurrency limit with tokens-per-minute quota?

## 15. Sliding window generation rate limit

1. **Understand:** Allow at most L requests per user in W seconds.
2. **Example:** L=2,W=10, arrivals 1,2,3 → third denied.
3. **Brute:** Scan all historical requests each time.
4. **Brute complexity:** O(n²) total and unbounded history.
5. **Observation:** Times older than `now-W` never matter again.
6. **Better:** Evict expired times from front of deque.
7. **Structure:** Deque per user.
8. **Logic:** Evict, check length, append if allowed.
9. **Dry run:** At t=12, t=1 expires; new request fits.
10. **Code:**
   ```python
   from collections import deque  # Fast expiry from the front.
   def allow(times, now, limit, window):
       while times and times[0] <= now - window:  # Remove expired calls.
           times.popleft()  # Keep active window only.
       if len(times) >= limit: return False  # Deny full window.
       times.append(now)  # Record admitted call.
       return True  # Admission succeeded.
   ```
11. **Comments:** Each line documents the window invariant.
12. **Time:** Amortized O(1) per request.
13. **Space:** O(L) per user.
14. **Edges:** Timestamp order, clock skew, distributed workers.
15. **Alternative:** Redis sorted set or database RPC for shared state, as production requires.
16. **Follow-up:** Fixed versus sliding windows and burst behavior.

## 16. Find first missing scene ID

1. **Understand:** Given finished IDs, find smallest positive ID not finished.
2. **Example:** `{1,2,4}` → 3.
3. **Brute:** Sort IDs then scan.
4. **Brute complexity:** O(n log n).
5. **Observation:** Membership of consecutive integers is all that matters.
6. **Better:** Hash set then increment from 1.
7. **Structure:** Set.
8. **Logic:** Start at 1; while present, advance.
9. **Dry run:** 1 yes, 2 yes, 3 no → 3.
10. **Code:**
   ```python
   def first_gap(ids):
       present = set(ids)  # Constant-time expected membership.
       expected = 1  # Lesson numbering starts at one.
       while expected in present:  # Skip complete prefix.
           expected += 1  # Check the next scene.
       return expected  # First missing ID.
   ```
11. **Comments:** Every line explains the invariant.
12. **Time:** Expected O(n).
13. **Space:** O(n).
14. **Edges:** Empty input → 1; duplicates ignored; negative IDs ignored.
15. **Alternative:** Boolean array if max scene count is small and known.
16. **Follow-up:** Maintain first gap online using the pending-map method in problem 1.

## 17. Select best visual candidate

1. **Understand:** Pick highest scoring candidate that passes required gates.
2. **Example:** scores A=.8 fail, B=.7 pass → B.
3. **Brute:** Sort every candidate by score then scan.
4. **Brute complexity:** O(k log k).
5. **Observation:** Only one maximum is needed.
6. **Better:** Single scan with predicate.
7. **Structure:** One best record.
8. **Logic:** Skip failures; replace best if score improves.
9. **Dry run:** A skipped; B becomes best.
10. **Code:**
   ```python
   def best_candidate(candidates):
       best = None  # No passing candidate yet.
       for candidate in candidates:  # Inspect each once.
           if not candidate["passes"]: continue  # Respect hard gate.
           if best is None or candidate["score"] > best["score"]:  # Better valid choice.
               best = candidate  # Save winner.
       return best  # None means local fallback is needed.
   ```
11. **Comments:** Each code line explains selection.
12. **Time:** O(k).
13. **Space:** O(1).
14. **Edges:** Ties need stable policy; score `NaN` must be rejected.
15. **Alternative:** Heap if candidates stream and top m are needed.
16. **Follow-up:** How do you measure false passes/false rejects of quality heuristics?

## 18. Detect a cycle in a scene relation graph

1. **Understand:** Decide if node relations contain a directed cycle.
2. **Example:** A→B, B→A is cyclic.
3. **Brute:** Start DFS from each node without shared state.
4. **Brute complexity:** O(v(v+e)).
5. **Observation:** DFS colors distinguish current path from finished nodes.
6. **Better:** Three-state DFS.
7. **Structure:** Adjacency list and color map.
8. **Logic:** Gray neighbor means back edge/cycle.
9. **Dry run:** A gray → B gray → A gray, return true.
10. **Code:**
   ```python
   def has_cycle(graph):
       color = {}  # 0 absent, 1 active, 2 done.
       def visit(node):
           if color.get(node) == 1: return True  # Back edge found.
           if color.get(node) == 2: return False  # Already safe.
           color[node] = 1  # Enter recursion path.
           for child in graph.get(node, []):  # Explore outgoing links.
               if visit(child): return True  # Propagate cycle.
           color[node] = 2  # Finish node.
           return False  # No cycle below it.
       return any(visit(node) for node in graph if color.get(node) != 2)  # Check components.
   ```
11. **Comments:** Color transitions are commented.
12. **Time:** O(v+e).
13. **Space:** O(v) including recursion.
14. **Edges:** Self-loop is cycle; Python recursion depth on huge graph.
15. **Alternative:** Kahn sort, compare removed count with v.
16. **Follow-up:** How should a diagram renderer show a real feedback loop?

## 19. Group related narration tokens for exact anchors

1. **Understand:** Check whether every required literal appears in visible text.
2. **Example:** required `{API, JSON}`, visible `API call returns JSON` → pass.
3. **Brute:** Scan full visible string per anchor.
4. **Brute complexity:** O(a × text length).
5. **Observation:** Tokenize once for many simple anchors.
6. **Better:** Normalize/tokenize and set lookup.
7. **Structure:** Hash set.
8. **Logic:** Casefold tokens, compare required set.
9. **Dry run:** visible set includes API/JSON, difference empty.
10. **Code:**
   ```python
   import re  # Token boundary parser.
   def missing_anchors(required, visible):
       words = set(re.findall(r"\w+", visible.casefold()))  # Index visible tokens.
       return {anchor for anchor in required if anchor.casefold() not in words}  # Find omissions.
   ```
11. **Comments:** Both meaningful lines explain the set use.
12. **Time:** O(text length + a) expected.
13. **Space:** O(unique tokens + a).
14. **Edges:** Multiword phrases, punctuation, formula symbols need exact substring or richer parser.
15. **Alternative:** Trie/Aho-Corasick for many phrase anchors.
16. **Follow-up:** Why should a numeric anchor need exact matching rather than fuzzy synonyms?

## 20. Efficient lookup of icon cache entries

1. **Understand:** Given an icon name, find cached SVG or fetch remotely.
2. **Example:** `mdi:book` repeated ten times should fetch once.
3. **Brute:** Fetch on every request.
4. **Brute complexity:** O(q) network calls for q queries.
5. **Observation:** Keyed reuse prevents repeat latency.
6. **Better:** Dictionary cache (with durable file cache if needed).
7. **Structure:** Hash map.
8. **Logic:** Check key; fetch/store on miss.
9. **Dry run:** First book misses/fetches; later book hits.
10. **Code:**
   ```python
   def cached_icon(name, cache, fetch):
       if name in cache:  # Fast repeated lookup.
           return cache[name]  # Reuse known asset.
       svg = fetch(name)  # Pay network cost on miss.
       cache[name] = svg  # Save validated result.
       return svg  # Return asset.
   ```
11. **Comments:** Each line states cache behavior.
12. **Time:** Expected O(1) hit; miss includes network.
13. **Space:** O(unique assets).
14. **Edges:** Failed fetch caching, stale content, concurrent duplicate fetch.
15. **Alternative:** LRU cache for bounded memory.
16. **Follow-up:** How to ensure icon lookup does not fetch arbitrary private network URLs?

## 21. Least recently used icon cache

1. **Understand:** Keep only k recently used icons.
2. **Example:** k=2, access A,B,A,C → evict B.
3. **Brute:** Track timestamps and scan minimum on eviction.
4. **Brute complexity:** O(k) per eviction.
5. **Observation:** Need order plus direct lookup.
6. **Better:** Ordered hash map.
7. **Structure:** `OrderedDict`.
8. **Logic:** Move hit to end; evict oldest on overflow.
9. **Dry run:** A,B → access A gives B,A → add C gives A,C.
10. **Code:**
   ```python
   from collections import OrderedDict  # Maintains recency order.
   def put_lru(cache, key, value, capacity):
       cache[key] = value  # Insert or refresh value.
       cache.move_to_end(key)  # Mark newest use.
       if len(cache) > capacity:  # Bound memory.
           cache.popitem(last=False)  # Evict oldest.
   ```
11. **Comments:** Each line explains recency.
12. **Time:** O(1) average per update.
13. **Space:** O(k).
14. **Edges:** Capacity 0; large asset size suggests byte-based capacity.
15. **Alternative:** Linked list + hash map implemented manually.
16. **Follow-up:** How to make cache safe across multiple worker processes?

## 22. Find duplicate job IDs under concurrent admission

1. **Understand:** Detect an ID collision before creating a DB row.
2. **Example:** generated IDs `[a,b,a]` has collision `a`.
3. **Brute:** Compare each new ID with all previous.
4. **Brute complexity:** O(n²).
5. **Observation:** Database primary key is final authority, but set detects in memory.
6. **Better:** Hash membership and retry on conflict.
7. **Structure:** Set or unique DB index.
8. **Logic:** Generate, attempt insert, regenerate if collision.
9. **Dry run:** second `a` conflicts; next random ID attempted.
10. **Code:**
   ```python
   def unique_id(generate, exists):
       for _ in range(5):  # Bound retries.
           candidate = generate()  # Draw a fresh random ID.
           if not exists(candidate):  # Check durable uniqueness.
               return candidate  # Reserve via atomic DB insert next.
       raise RuntimeError("id collision")  # Fail on repeated conflict.
   ```
11. **Comments:** Each line explains safety; `exists` alone is race prone.
12. **Time:** Expected O(1) attempts; bounded O(5) checks.
13. **Space:** O(1).
14. **Edges:** Read-before-insert race requires DB primary key/transaction.
15. **Alternative:** UUID with unique constraint; existing 12-hex ID has finite collision space.
16. **Follow-up:** Estimate birthday collision probability for 48-bit IDs at high job counts.

## 23. Merge adjacent caption words into phrases

1. **Understand:** Split a word list into phrases of at most m words.
2. **Example:** 7 words, m=3 → sizes 3,3,1.
3. **Brute:** Append word-by-word and check current phrase.
4. **Brute complexity:** O(n), but repeated string concatenation can cause O(n²) character copies.
5. **Observation:** Slice the word array in chunks.
6. **Better:** Step by m and join once per chunk.
7. **Structure:** List of words and list of phrases.
8. **Logic:** For start=0,m,2m..., join slice.
9. **Dry run:** starts 0,3,6.
10. **Code:**
   ```python
   def caption_phrases(text, max_words):
       if max_words <= 0: raise ValueError("max_words")  # Prevent infinite step.
       words = text.split()  # Tokenize once.
       return [" ".join(words[i:i + max_words]) for i in range(0, len(words), max_words)]  # Group.
   ```
11. **Comments:** Meaningful lines state bounds and grouping.
12. **Time:** O(total characters).
13. **Space:** O(total characters) for output.
14. **Edges:** Empty text, Unicode punctuation, sentence boundary preferences.
15. **Alternative:** Greedy sentence-aware packing.
16. **Follow-up:** Align phrase display times with word timestamps.

## 24. Merge timestamped word intervals into caption windows

1. **Understand:** Group successive word intervals with gap <= g.
2. **Example:** `[0,1],[1.1,2],[4,5]`, g=.2 → first two grouped.
3. **Brute:** Compare every interval to all later intervals.
4. **Brute complexity:** O(n²).
5. **Observation:** Sorted intervals need only comparison to current group's end.
6. **Better:** Linear interval merge.
7. **Structure:** Output list.
8. **Logic:** Extend last group or start new group.
9. **Dry run:** gap .1 merges; gap 2 starts new.
10. **Code:**
   ```python
   def merge_windows(intervals, gap):
       merged = []  # Final caption windows.
       for start, end in sorted(intervals):  # Ensure time order.
           if merged and start <= merged[-1][1] + gap:  # Small gap.
               merged[-1][1] = max(merged[-1][1], end)  # Extend current window.
           else: merged.append([start, end])  # Begin new window.
       return merged  # Ordered nonclose windows.
   ```
11. **Comments:** Code explains time-order invariant.
12. **Time:** O(n log n) including sort; O(n) if already sorted.
13. **Space:** O(n).
14. **Edges:** Overlap, reversed intervals, negative timestamps.
15. **Alternative:** Streaming merge when TTS word timestamps arrive sorted.
16. **Follow-up:** Respect max caption words as well as time gap.

## 25. Find longest silent gap in narration timestamps

1. **Understand:** Detect the longest silence between ordered spoken intervals.
2. **Example:** `[0,2],[2.3,4],[7,8]` → 3 seconds.
3. **Brute:** Compare every end with every later start.
4. **Brute complexity:** O(n²).
5. **Observation:** Only adjacent intervals in time can define an empty gap.
6. **Better:** Sort then scan adjacent intervals.
7. **Structure:** Sorted array and maximum scalar.
8. **Logic:** Track latest covered end; measure next start minus it.
9. **Dry run:** gaps .3 and 3; max 3.
10. **Code:**
   ```python
   def longest_gap(intervals):
       covered_end, largest = None, 0.0  # Track speech coverage and best silence.
       for start, end in sorted(intervals):  # Process in time order.
           if covered_end is not None: largest = max(largest, start - covered_end)  # Gap.
           covered_end = max(covered_end or end, end)  # Account for overlap.
       return largest  # Longest internal silence.
   ```
11. **Comments:** Each line describes coverage update.
12. **Time:** O(n log n), O(n) if sorted.
13. **Space:** O(n) sort, O(1) scan.
14. **Edges:** Empty intervals, silence before first/after last needs total duration.
15. **Alternative:** Direct waveform voice activity detection, a different problem.
16. **Follow-up:** Distinguish intentional boundary pause from accidental dead air.

## 26. Find k slowest scene stages from logs

1. **Understand:** Return k largest `(duration,scene)` records.
2. **Example:** `[2,9,4]`, k=2 → `[9,4]`.
3. **Brute:** Sort all records descending.
4. **Brute complexity:** O(n log n).
5. **Observation:** Only k winners need to be retained.
6. **Better:** Min-heap of size k.
7. **Structure:** Heap.
8. **Logic:** Push until k, replace root for larger value.
9. **Dry run:** heap 2,9; 4 replaces 2 → 4,9.
10. **Code:**
   ```python
   import heapq  # Efficient top-k structure.
   def slowest(rows, k):
       heap = []  # Smallest selected duration stays at root.
       for duration, scene in rows:  # Stream log rows.
           item = (duration, scene)  # Comparable record.
           if len(heap) < k: heapq.heappush(heap, item)  # Fill heap.
           elif k and item > heap[0]: heapq.heapreplace(heap, item)  # Improve top-k.
       return sorted(heap, reverse=True)  # Present slowest first.
   ```
11. **Comments:** Each line explains heap state.
12. **Time:** O(n log k + k log k).
13. **Space:** O(k).
14. **Edges:** k=0, ties, missing/negative durations.
15. **Alternative:** Quickselect O(n) average for a static array.
16. **Follow-up:** How to track p95 rather than only maximum?

## 27. Compute rolling p95 of render times

1. **Understand:** Estimate 95th percentile of recent render times.
2. **Example:** sorted `[1,2,3,4,10]` nearest-rank p95 → 10.
3. **Brute:** Sort all historical times on each query.
4. **Brute complexity:** O(n log n) per query and unbounded memory.
5. **Observation:** Use bounded recent window for operational signal.
6. **Better:** Maintain last W values; sort only on query (simple exact bounded design).
7. **Structure:** Fixed-size deque.
8. **Logic:** Append and evict oldest, sort snapshot, nearest-rank index.
9. **Dry run:** W=5 gives sorted example and index ceil(.95×5)-1=4.
10. **Code:**
   ```python
   from collections import deque  # Bounded recent sample window.
   from math import ceil  # Nearest-rank index.
   def p95(values):
       if not values: return None  # No measured jobs.
       ordered = sorted(values)  # Exact bounded snapshot.
       return ordered[ceil(.95 * len(ordered)) - 1]  # 95th percentile sample.
   recent = deque(maxlen=1000)  # Retain only recent observations.
   ```
11. **Comments:** Every meaningful line states the measurement rule.
12. **Time:** O(W log W) per query.
13. **Space:** O(W).
14. **Edges:** Small W yields coarse percentile; outliers; use consistent duration units.
15. **Alternative:** Two balanced ordered multisets or approximate quantile sketch.
16. **Follow-up:** Why is p95 more useful than average for user wait time?

## 28. Retry a failed provider with exponential backoff

1. **Understand:** Produce bounded delays for transient failures.
2. **Example:** base 1, cap 5 → 1,2,4,5.
3. **Brute:** Retry immediately forever.
4. **Brute complexity:** Unbounded calls/load and no termination.
5. **Observation:** Delay growth reduces overload and cap limits waiting.
6. **Better:** Exponential backoff with bounded attempts and jitter.
7. **Structure:** Counter; no complex DS.
8. **Logic:** `min(cap, base*2^attempt)` plus random jitter.
9. **Dry run:** attempts 0..3 yield 1,2,4,5 before jitter.
10. **Code:**
   ```python
   import random  # Spread synchronized retries.
   def delays(attempts, base=1.0, cap=5.0):
       for attempt in range(attempts):  # Bound retry count.
           ceiling = min(cap, base * (2 ** attempt))  # Exponential capped delay.
           yield random.uniform(0, ceiling)  # Full jitter avoids herd behavior.
   ```
11. **Comments:** Each line describes retry policy.
12. **Time:** O(attempts).
13. **Space:** O(1) generator state.
14. **Edges:** Do not retry validation/auth errors; honor provider `Retry-After`.
15. **Alternative:** Token bucket admission prevents many 429s before retry.
16. **Follow-up:** How to preserve idempotency if the first provider call succeeded but response was lost?

## 29. Hash document content for deduplication

1. **Understand:** Identify identical uploads without loading all bytes in memory.
2. **Example:** Two byte-identical PDFs yield same SHA-256 digest.
3. **Brute:** Compare every upload byte-for-byte with prior uploads.
4. **Brute complexity:** O(number of files × file size) per new upload.
5. **Observation:** Streaming content hash is a compact lookup key.
6. **Better:** Hash blocks and check digest index.
7. **Structure:** Hash object plus database unique index/cache.
8. **Logic:** Read chunks, update digest, use digest for candidate match.
9. **Dry run:** Blocks A,B hash to one final digest; same bytes repeat it.
10. **Code:**
   ```python
   import hashlib  # Cryptographic content hash.
   def sha256_file(path):
       digest = hashlib.sha256()  # Initialize streaming digest.
       with open(path, "rb") as stream:  # Read binary bytes.
           for chunk in iter(lambda: stream.read(1 << 20), b""):  # Bounded 1 MB blocks.
               digest.update(chunk)  # Include next block.
       return digest.hexdigest()  # Stable content identifier.
   ```
11. **Comments:** Lines explain bounded memory and content identity.
12. **Time:** O(file bytes).
13. **Space:** O(1 MB) buffer.
14. **Edges:** Same content across users must still honor access isolation; hash collision is extremely unlikely but not logical proof.
15. **Alternative:** ETag/object-store checksums if trustworthy.
16. **Follow-up:** Can cross-user deduplication leak whether another user uploaded a file?

## 30. Plan a cleanup pass for temporary job files

1. **Understand:** Select jobs older than a retention cutoff, preserving active jobs.
2. **Example:** completed at day 1 and running at day 1; cutoff day 2 → only completed qualifies.
3. **Brute:** Scan every file and infer state from names.
4. **Brute complexity:** O(all files), unsafe because names do not prove status.
5. **Observation:** Job metadata plus timestamp is the authority.
6. **Better:** Filter durable records by terminal status and age; verify path containment before deletion.
7. **Structure:** Status set and filtered list; DB index `(status, completed_at)` in scale version.
8. **Logic:** Query terminal old jobs, resolve each path under root, delete only verified directory.
9. **Dry run:** Completed old passes; running old fails status condition.
10. **Code:**
   ```python
   from pathlib import Path  # Safe resolved path checks.
   def cleanup_candidates(rows, cutoff, root):
       base = Path(root).resolve()  # Canonical allowed root.
       for row in rows:  # Inspect metadata, not just filenames.
           if row["status"] not in {"completed", "failed", "canceled"}: continue  # Keep live jobs.
           if row["completed_at"] >= cutoff: continue  # Keep recent jobs.
           target = (base / row["id"]).resolve()  # Resolve candidate path.
           if target.parent == base: yield target  # Only direct child of allowed root.
   ```
11. **Comments:** Every meaningful line explains safety condition.
12. **Time:** O(n) metadata rows plus filesystem work.
13. **Space:** O(1) generator state.
14. **Edges:** Symlinks, incomplete DB state, legal retention, shared volume races; deletion requires separate authorization/policy.
15. **Alternative:** Object-store lifecycle policy for durable media plus explicit temp cleanup worker.
16. **Follow-up:** How to make cleanup safe if a worker restarts a supposedly stale job?

## How to practice

For each problem, say the brute force method and its cost before giving the better data structure. Then dry-run a small example, state the invariant, and name one case where the algorithm would be wrong if an assumption changed. The highest-priority exercises for this repository are 1, 2, 3, 5, 6, 8, 9, 10, 15, and 26.
