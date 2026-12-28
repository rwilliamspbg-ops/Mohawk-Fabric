use crate::contract::PlacementPlan;

/// Validate that node shards cover every layer exactly once.
///
/// This is a scaffold for the deterministic placement contract: no overlaps,
/// no gaps, and no shard beyond the model. The full planner still needs model
/// metadata, memory model, and migration rules.
pub fn validate_plan(plan: &PlacementPlan) -> Result<(), String> {
    if plan.total_layers == 0 {
        return Err("total_layers must be greater than zero".to_string());
    }

    let mut covered = vec![false; plan.total_layers as usize];
    for shard in &plan.nodes {
        if shard.layer_start >= shard.layer_end {
            return Err(format!(
                "shard {} has an empty or reversed layer range",
                shard.node_id
            ));
        }

        let start = shard.layer_start as usize;
        let end = shard.layer_end as usize;
        if end > plan.total_layers as usize {
            return Err(format!(
                "shard {} ends at layer {} but total_layers is {}",
                shard.node_id, end, plan.total_layers
            ));
        }

        for (offset, slot) in covered[start..end].iter_mut().enumerate() {
            let layer = start + offset;
            if *slot {
                return Err(format!("layer {layer} is covered more than once"));
            }
            *slot = true;
        }
    }

    if let Some(layer) = covered.iter().position(|ok| !ok) {
        return Err(format!("coverage gap at layer {layer}"));
    }

    Ok(())
}

#[cfg(test)]
mod tests {
    use super::validate_plan;
    use crate::contract::{NodeShard, PlacementPlan};

    fn shard(node_id: &str, start: u32, end: u32) -> NodeShard {
        NodeShard {
            node_id: node_id.to_string(),
            layer_start: start,
            layer_end: end,
            weight_bytes: 1,
            transport: "ggml-rpc".to_string(),
        }
    }

    #[test]
    fn accepts_complete_plan() {
        let plan = PlacementPlan {
            schema: "mohawk.placement_plan".to_string(),
            plan_id: "plan-1".to_string(),
            created_at: "2026-01-01T00:00:00Z".to_string(),
            model_digest: "sha256:model".to_string(),
            total_layers: 4,
            nodes: vec![shard("a", 0, 2), shard("b", 2, 4)],
        };
        assert!(validate_plan(&plan).is_ok());
    }

    #[test]
    fn rejects_overlap() {
        let plan = PlacementPlan {
            schema: "mohawk.placement_plan".to_string(),
            plan_id: "plan-1".to_string(),
            created_at: "2026-01-01T00:00:00Z".to_string(),
            model_digest: "sha256:model".to_string(),
            total_layers: 4,
            nodes: vec![shard("a", 0, 3), shard("b", 2, 4)],
        };
        assert!(validate_plan(&plan).is_err());
    }

    #[test]
    fn rejects_gap() {
        let plan = PlacementPlan {
            schema: "mohawk.placement_plan".to_string(),
            plan_id: "plan-1".to_string(),
            created_at: "2026-01-01T00:00:00Z".to_string(),
            model_digest: "sha256:model".to_string(),
            total_layers: 4,
            nodes: vec![shard("a", 0, 2), shard("b", 3, 4)],
        };
        assert!(validate_plan(&plan).is_err());
    }

    #[test]
    fn rejects_empty_plan() {
        let plan = PlacementPlan {
            schema: "mohawk.placement_plan".to_string(),
            plan_id: "plan-1".to_string(),
            created_at: "2026-01-01T00:00:00Z".to_string(),
            model_digest: "sha256:model".to_string(),
            total_layers: 0,
            nodes: vec![],
        };
        assert!(validate_plan(&plan).is_err());
    }
}
