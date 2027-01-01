package main

import (
	"math"
	"sort"
	"time"
)

// Point is one sample.
type Point struct {
	T time.Time
	V float64
}

// ChangePoint marks where a series' level shifts.
type ChangePoint struct {
	Time       time.Time `json:"time"`
	BeforeMean float64   `json:"before_mean"`
	AfterMean  float64   `json:"after_mean"`
}

// Stats summarizes one series; NaN and Inf samples are left out and counted.
type Stats struct {
	Points       int           `json:"points"`
	Missing      int           `json:"missing" jsonschema:"NaN or infinite samples left out (e.g. a ratio with no traffic)"`
	Min          *float64      `json:"min"`
	Max          *float64      `json:"max"`
	Mean         *float64      `json:"mean"`
	First        *float64      `json:"first"`
	Last         *float64      `json:"last"`
	ChangePoints []ChangePoint `json:"change_points"`
}

// Change point search (binary segmentation): at most maxChangePoints, each
// side at least minSegment points. Noise is estimated once per series from
// sample-to-sample differences (median absolute deviation), which level
// shifts barely move; a split counts if its shift exceeds 3 x that noise and
// 5% of the series' mean magnitude. Among candidates, the split with the
// largest shift x sqrt(n_left x n_right / n) wins (the CUSUM statistic).
const (
	maxChangePoints = 3
	minSegment      = 4
)

func summarize(points []Point) Stats {
	var clean []Point
	missing := 0
	for _, p := range points {
		if math.IsNaN(p.V) || math.IsInf(p.V, 0) {
			missing++
			continue
		}
		clean = append(clean, p)
	}
	s := Stats{Points: len(clean), Missing: missing, ChangePoints: []ChangePoint{}}
	if len(clean) == 0 {
		return s
	}
	mn, mx, sum := clean[0].V, clean[0].V, 0.0
	for _, p := range clean {
		mn, mx, sum = math.Min(mn, p.V), math.Max(mx, p.V), sum+p.V
	}
	mean := sum / float64(len(clean))
	first, last := clean[0].V, clean[len(clean)-1].V
	s.Min, s.Max, s.Mean, s.First, s.Last = ptr(round(mn)), ptr(round(mx)), ptr(round(mean)), ptr(round(first)), ptr(round(last))
	s.ChangePoints = changePoints(clean, math.Abs(mean))
	return s
}

func changePoints(pts []Point, scale float64) []ChangePoint {
	noise := noiseSD(pts)
	var idx []int
	var split func(lo, hi int)
	split = func(lo, hi int) {
		if len(idx) >= maxChangePoints || hi-lo < 2*minSegment {
			return
		}
		best, bestScore := -1, 0.0
		for k := lo + minSegment; k <= hi-minSegment; k++ {
			shift := math.Abs(meanOf(pts[k:hi]) - meanOf(pts[lo:k]))
			if shift <= 3*noise || shift <= 0.05*scale {
				continue
			}
			nl, nr := float64(k-lo), float64(hi-k)
			if score := shift * math.Sqrt(nl*nr/(nl+nr)); score > bestScore {
				best, bestScore = k, score
			}
		}
		if best < 0 {
			return
		}
		idx = append(idx, best)
		split(lo, best)
		split(best, hi)
	}
	split(0, len(pts))
	sort.Ints(idx)
	out := []ChangePoint{}
	bounds := append(append([]int{0}, idx...), len(pts))
	for i, k := range idx {
		out = append(out, ChangePoint{
			Time:       pts[k].T.UTC(),
			BeforeMean: round(meanOf(pts[bounds[i]:k])),
			AfterMean:  round(meanOf(pts[k:bounds[i+2]])),
		})
	}
	return out
}

// noiseSD estimates the sample noise from first differences:
// 1.4826 x MAD(diffs) / sqrt(2).
func noiseSD(pts []Point) float64 {
	if len(pts) < 3 {
		return 0
	}
	d := make([]float64, len(pts)-1)
	for i := 1; i < len(pts); i++ {
		d[i-1] = pts[i].V - pts[i-1].V
	}
	med := median(d)
	dev := make([]float64, len(d))
	for i, v := range d {
		dev[i] = math.Abs(v - med)
	}
	return 1.4826 * median(dev) / math.Sqrt2
}

func median(v []float64) float64 {
	c := append([]float64(nil), v...)
	sort.Float64s(c)
	n := len(c)
	if n%2 == 1 {
		return c[n/2]
	}
	return (c[n/2-1] + c[n/2]) / 2
}

func meanOf(ps []Point) float64 {
	s := 0.0
	for _, p := range ps {
		s += p.V
	}
	return s / float64(len(ps))
}

// round keeps 4 significant figures: enough to reason with, fewer tokens.
func round(v float64) float64 {
	if v == 0 || math.IsNaN(v) || math.IsInf(v, 0) {
		return v
	}
	mag := math.Pow(10, 3-math.Floor(math.Log10(math.Abs(v))))
	return math.Round(v*mag) / mag
}

func ptr(v float64) *float64 { return &v }
