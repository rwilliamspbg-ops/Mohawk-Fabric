package flagg

import (
	"math"
	"testing"
)

func TestMultiKrumAggregateExcludesOutlier(t *testing.T) {
	updates := [][]float64{
		{0, 0},
		{0.1, 0},
		{-0.1, 0},
		{0, 0.1},
		{100, 100},
	}

	aggregated, selected, _, err := MultiKrumAggregate(updates, 1, 0)
	if err != nil {
		t.Fatalf("MultiKrumAggregate: %v", err)
	}
	if len(aggregated) != 2 {
		t.Fatalf("aggregated length = %d, want 2", len(aggregated))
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

func TestMultiKrumRejectsNonFinite(t *testing.T) {
	updates := [][]float64{
		{0, 0},
		{0.1, 0},
		{-0.1, 0},
		{0, 0.1},
		{math.NaN(), 0},
	}

	if _, _, _, err := MultiKrumAggregate(updates, 1, 0); err == nil {
		t.Fatal("expected non-finite input to be rejected")
	}
}

func TestMultiKrumRejectsDimensionMismatch(t *testing.T) {
	updates := [][]float64{
		{0, 0},
		{0.1, 0},
		{-0.1, 0},
		{0, 0.1},
		{1, 2, 3},
	}

	if _, _, _, err := MultiKrumAggregate(updates, 1, 0); err == nil {
		t.Fatal("expected dimension mismatch to be rejected")
	}
}
