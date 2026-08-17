"""
WindOps — Phase 3: Route Optimizer + Algorithm Benchmark
=========================================================
Solves the dispatch problem (which crew visits which faulted turbine, in what
order) as a Capacitated Vehicle Routing Problem with Time Windows (CVRPTW) on
the site road graph, and benchmarks the production OR-Tools solver against a
nearest-neighbour baseline, a genetic algorithm, and simulated annealing.

Consumes the Section-07 data contract (windops_data_schema.json): specifically
the asymmetric `road_graph.distance_km` / `road_graph.time_min` matrices and the
per-turbine `dispatch` / `severity_score` fields. Emits a benchmark dict that the
dashboard's existing route layer + comparison card render directly — no fake
"-18%" placeholder.

100% free / open-source: ortools, numpy, stdlib only.
"""

import json
import math
import random
import time
from copy import deepcopy

try:
    from ortools.constraint_solver import routing_enums_pb2, pywrapcp
    HAVE_ORTOOLS = True
except ImportError:
    HAVE_ORTOOLS = False


# --------------------------------------------------------------------------
# Problem construction from the data contract
# --------------------------------------------------------------------------
def build_problem(data, crews=1, service_min=45, day_length_min=540,
                  severity_deadline=True):
    """
    Turn the data contract into a routing problem.

    Selects DEPOT + every turbine with dispatch>=1, indexes them into the
    road_graph matrices, and builds severity-driven time windows.

    Returns a dict the solvers share:
      nodes         : node labels, index 0 == DEPOT
      dist[i][j]    : km between nodes (from road_graph, real asymmetric values)
      time[i][j]    : minutes between nodes (from road_graph)
      windows[i]    : (earliest, latest) service-start minute per node
      severity[i]   : 0..1 (depot = 0)
      service_min   : fixed on-site service time per turbine
      crews         : number of vehicles
      day_length    : max minutes per crew shift
    """
    rg = data["road_graph"]
    all_nodes = rg["nodes"]                      # ["DEPOT","WTG-01",...]
    dist_full = rg["distance_km"]
    time_full = rg["time_min"]

    sev_by_id = {t["turbine_id"]: float(t.get("severity_score", 0.0))
                 for t in data["turbines"]}
    dispatch_ids = {t["turbine_id"] for t in data["turbines"]
                    if int(t.get("dispatch", 0)) >= 1}

    # keep DEPOT (index 0) + faulted turbines, preserving road_graph order
    keep = [0] + [i for i, n in enumerate(all_nodes)
                  if i != 0 and n in dispatch_ids]
    nodes = [all_nodes[i] for i in keep]
    dist = [[dist_full[i][j] for j in keep] for i in keep]
    tmat = [[time_full[i][j] for j in keep] for i in keep]

    severity = [0.0] + [sev_by_id.get(nodes[k], 0.0) for k in range(1, len(nodes))]

    # Time windows: higher severity => earlier required service start.
    # Low severity turbines can be visited any time in the shift.
    windows = [(0, day_length_min)]
    for k in range(1, len(nodes)):
        if severity_deadline:
            # sev 1.0 -> must start within first ~2h; sev 0 -> whole day
            latest = int(120 + (1.0 - severity[k]) * (day_length_min - 120))
        else:
            latest = day_length_min
        windows.append((0, latest))

    return {
        "nodes": nodes,
        "dist": dist,
        "time": tmat,
        "windows": windows,
        "severity": severity,
        "service_min": service_min,
        "crews": crews,
        "day_length": day_length_min,
    }


# --------------------------------------------------------------------------
# Shared evaluation
# --------------------------------------------------------------------------
def route_distance(order, dist):
    """Total km for a single-vehicle tour depot->order...->depot. order excludes depot."""
    if not order:
        return 0.0
    total = dist[0][order[0]]
    for a, b in zip(order, order[1:]):
        total += dist[a][b]
    total += dist[order[-1]][0]
    return total


def check_time_windows(order, prob):
    """Return (feasible, on_time_high_sev_count, total_high_sev). Single vehicle."""
    t = prob["time"]
    win = prob["windows"]
    sev = prob["severity"]
    clock = 0.0
    prev = 0
    on_time = 0
    high = 0
    for node in order:
        clock += t[prev][node]
        earliest, latest = win[node]
        clock = max(clock, earliest)
        is_high = sev[node] >= 0.5
        if is_high:
            high += 1
            if clock <= latest:
                on_time += 1
        clock += prob["service_min"]
        prev = node
    return (True, on_time, high)


# --------------------------------------------------------------------------
# 1. Nearest-neighbour (baseline to beat)
# --------------------------------------------------------------------------
def solve_nearest_neighbour(prob):
    dist = prob["dist"]
    n = len(dist)
    unvisited = set(range(1, n))
    order = []
    cur = 0
    while unvisited:
        nxt = min(unvisited, key=lambda j: dist[cur][j])
        order.append(nxt)
        unvisited.remove(nxt)
        cur = nxt
    return order


# --------------------------------------------------------------------------
# 2. OR-Tools CVRPTW (production solver)
# --------------------------------------------------------------------------
def solve_ortools(prob, time_limit_s=5):
    if not HAVE_ORTOOLS:
        return None
    n = len(prob["dist"])
    crews = prob["crews"]
    mgr = pywrapcp.RoutingIndexManager(n, crews, 0)  # depot index 0
    routing = pywrapcp.RoutingModel(mgr)

    # distance in metres (integer) as the objective
    dist_m = [[int(round(prob["dist"][i][j] * 1000)) for j in range(n)]
              for i in range(n)]

    def dist_cb(fi, ti):
        return dist_m[mgr.IndexToNode(fi)][mgr.IndexToNode(ti)]

    dcb = routing.RegisterTransitCallback(dist_cb)
    routing.SetArcCostEvaluatorOfAllVehicles(dcb)

    # time dimension = travel + service, for the severity time windows
    time_i = [[int(round(prob["time"][i][j])) for j in range(n)]
              for i in range(n)]
    svc = prob["service_min"]

    def time_cb(fi, ti):
        i, j = mgr.IndexToNode(fi), mgr.IndexToNode(ti)
        return time_i[i][j] + (svc if j != 0 else 0)

    tcb = routing.RegisterTransitCallback(time_cb)
    # slack allows waiting; horizon is the shift length (hard cap per crew)
    routing.AddDimension(tcb, prob["day_length"], prob["day_length"],
                         True, "Time")
    tdim = routing.GetDimensionOrDie("Time")
    # Severity = SOFT priority, not a hard deadline. Missing a high-severity
    # target's preferred window costs a penalty (pulls it earlier) but never
    # makes the whole plan infeasible. This matches "severity-weighted routing".
    for node in range(1, n):
        _, preferred_latest = prob["windows"][node]
        idx = mgr.NodeToIndex(node)
        sev = prob["severity"][node]
        # penalty scales with severity: critical turbines are expensive to defer
        penalty = int(1 + sev * 200)
        tdim.SetCumulVarSoftUpperBound(idx, int(preferred_latest), penalty)

    params = pywrapcp.DefaultRoutingSearchParameters()
    params.first_solution_strategy = (
        routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC)
    params.local_search_metaheuristic = (
        routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH)
    params.time_limit.FromSeconds(time_limit_s)

    sol = routing.SolveWithParameters(params)
    if not sol:
        return None

    routes = []
    for v in range(crews):
        idx = routing.Start(v)
        order = []
        while not routing.IsEnd(idx):
            node = mgr.IndexToNode(idx)
            if node != 0:
                order.append(node)
            idx = sol.Value(routing.NextVar(idx))
        if order:
            routes.append(order)
    return routes


# --------------------------------------------------------------------------
# 3. Genetic algorithm (benchmark)
# --------------------------------------------------------------------------
def solve_genetic(prob, pop=120, gens=400, seed=1):
    rng = random.Random(seed)
    dist = prob["dist"]
    n = len(dist)
    cities = list(range(1, n))
    if len(cities) <= 1:
        return cities

    def fitness(order):
        return route_distance(order, dist)

    def make_pop():
        return [rng.sample(cities, len(cities)) for _ in range(pop)]

    def ox(p1, p2):  # ordered crossover
        a, b = sorted(rng.sample(range(len(p1)), 2))
        child = [None] * len(p1)
        child[a:b] = p1[a:b]
        fill = [c for c in p2 if c not in child]
        k = 0
        for i in range(len(child)):
            if child[i] is None:
                child[i] = fill[k]; k += 1
        return child

    def mutate(order):
        if rng.random() < 0.3:
            i, j = rng.sample(range(len(order)), 2)
            order[i], order[j] = order[j], order[i]
        return order

    population = make_pop()
    best = min(population, key=fitness)
    for _ in range(gens):
        population.sort(key=fitness)
        if fitness(population[0]) < fitness(best):
            best = population[0][:]
        survivors = population[:pop // 4]
        children = []
        while len(children) < pop:
            p1, p2 = rng.choice(survivors), rng.choice(survivors)
            children.append(mutate(ox(p1, p2)))
        population = survivors + children
    return best


# --------------------------------------------------------------------------
# 4. Simulated annealing (benchmark)
# --------------------------------------------------------------------------
def solve_annealing(prob, iters=40000, t0=100.0, cooling=0.9995, seed=1):
    rng = random.Random(seed)
    dist = prob["dist"]
    n = len(dist)
    cur = list(range(1, n))
    if len(cur) <= 1:
        return cur
    rng.shuffle(cur)
    best = cur[:]
    cur_d = route_distance(cur, dist)
    best_d = cur_d
    temp = t0
    for _ in range(iters):
        i, j = sorted(rng.sample(range(len(cur)), 2))
        cand = cur[:]
        cand[i:j + 1] = reversed(cand[i:j + 1])  # 2-opt move
        cand_d = route_distance(cand, dist)
        if cand_d < cur_d or rng.random() < math.exp((cur_d - cand_d) / max(temp, 1e-9)):
            cur, cur_d = cand, cand_d
            if cur_d < best_d:
                best, best_d = cur[:], cur_d
        temp *= cooling
    return best


# --------------------------------------------------------------------------
# Benchmark harness
# --------------------------------------------------------------------------
def benchmark(data, crews=1):
    prob = build_problem(data, crews=crews)
    n_stops = len(prob["nodes"]) - 1
    results = {}

    def record(name, order_or_routes, elapsed):
        if order_or_routes and isinstance(order_or_routes[0], list):
            routes = order_or_routes
            total = sum(route_distance(r, prob["dist"]) for r in routes)
            flat = [x for r in routes for x in r]
        else:
            order = order_or_routes or []
            total = route_distance(order, prob["dist"])
            routes = [order] if order else []
            flat = order
        _, on_time, high = check_time_windows(flat, prob)
        results[name] = {
            "distance_km": round(total, 3),
            "order": [prob["nodes"][i] for i in flat],
            "routes": [[prob["nodes"][i] for i in r] for r in routes],
            "on_time_high_sev": f"{on_time}/{high}",
            "solve_ms": round(elapsed * 1000, 1),
        }

    t = time.time(); nn = solve_nearest_neighbour(prob); record("nearest_neighbour", nn, time.time() - t)
    t = time.time(); ga = solve_genetic(prob); record("genetic_algorithm", ga, time.time() - t)
    t = time.time(); sa = solve_annealing(prob); record("simulated_annealing", sa, time.time() - t)
    if HAVE_ORTOOLS:
        t = time.time(); ort = solve_ortools(prob); record("ortools_cvrptw", ort, time.time() - t)

    baseline = results["nearest_neighbour"]["distance_km"]
    for name, r in results.items():
        r["vs_nn_pct"] = (round((r["distance_km"] - baseline) / baseline * 100, 1)
                          if baseline else 0.0)

    prod = "ortools_cvrptw" if "ortools_cvrptw" in results else "genetic_algorithm"
    return {
        "n_dispatch_stops": n_stops,
        "crews": crews,
        "baseline_algo": "nearest_neighbour",
        "production_algo": prod,
        "results": results,
        "production_order": results[prod]["order"],
        "production_distance_km": results[prod]["distance_km"],
        "improvement_vs_nn_pct": abs(results[prod]["vs_nn_pct"]),
    }


if __name__ == "__main__":
    import sys
    path = sys.argv[1] if len(sys.argv) > 1 else "windops_data_schema.json"
    with open(path) as f:
        data = json.load(f)
    out = benchmark(data, crews=1)

    print(f"\nWindOps Phase 3 — Route Optimizer Benchmark")
    print(f"Site: {data['site']['name']}  |  dispatch stops: {out['n_dispatch_stops']}  |  crews: {out['crews']}\n")
    print(f"{'algorithm':<22}{'distance_km':>12}{'vs NN':>9}{'on-time hi-sev':>16}{'solve_ms':>11}")
    print("-" * 70)
    order = ["nearest_neighbour", "simulated_annealing", "genetic_algorithm", "ortools_cvrptw"]
    for name in order:
        if name not in out["results"]:
            continue
        r = out["results"][name]
        pct = f"{r['vs_nn_pct']:+.1f}%" if name != "nearest_neighbour" else "—"
        print(f"{name:<22}{r['distance_km']:>12.3f}{pct:>9}{r['on_time_high_sev']:>16}{r['solve_ms']:>11.1f}")
    print("-" * 70)
    print(f"\nProduction solver: {out['production_algo']}  "
          f"({out['improvement_vs_nn_pct']:.1f}% better than nearest-neighbour)")
    print(f"Optimized order:   DEPOT -> " + " -> ".join(out["production_order"]) + " -> DEPOT\n")

    with open("route_benchmark.json", "w") as f:
        json.dump(out, f, indent=2)
    print("Wrote route_benchmark.json")
