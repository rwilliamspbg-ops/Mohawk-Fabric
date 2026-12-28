package main

import "testing"

func TestMultikrumSelectorExcludesOutlier(t *testing.T) {
	selector := MultikrumSelector{F: 1}
	updates := [][]float64{
		{0, 0},
		{0.1, 0},
		{-0.1, 0},
		{0, 0.1},
		{100, 100},
	}

	selected, err := selector.Select(updates, 0, 0)
	if err != nil {
		t.Fatalf("Select: %v", err)
	}
	if len(selected) != 2 {
		t.Fatalf("selected length = %d, want 2", len(selected))
	}
	for _, idx := range selected {
		if idx == 4 {
			t.Fatalf("outlier index 4 selected: %v", selected)
		}
	}
}
