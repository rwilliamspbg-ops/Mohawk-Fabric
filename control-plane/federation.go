package main

import "mohawk-fabric/control-plane/internal/flagg"

// UpdateSelector is the control-plane seam for Byzantine-robust update selection.
// MultikrumSelector is the Phase 1 implementation backed by the imported
// Sovereign-Mohawk-Proto MultiKrum code.
type UpdateSelector interface {
	Select(updates [][]float64, f, m int) ([]int, error)
}

type MultikrumSelector struct {
	F int
	M int
}

func (s MultikrumSelector) Select(updates [][]float64, f, m int) ([]int, error) {
	if f == 0 {
		f = s.F
	}
	if m == 0 {
		m = s.M
	}
	selected, _, err := flagg.MultiKrumSelect(updates, f, m)
	return selected, err
}
