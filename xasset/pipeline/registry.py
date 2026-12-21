# xasset/pipeline/registry.py
from xasset.pipeline.stage import Stage


class StageNotFound(Exception):
    pass


class StageRegistry:
    def __init__(self) -> None:
        self._stages: dict[str, dict[str, Stage]] = {}

    def register(self, stage: Stage) -> "StageRegistry":
        if stage.layer not in self._stages:
            self._stages[stage.layer] = {}
        for scene_type in stage.scene_types:
            self._stages[stage.layer][scene_type] = stage
        return self

    def get(self, layer: str, scene_type: str) -> Stage:
        if layer not in self._stages:
            raise StageNotFound(f"Stage layer '{layer}' not registered")
        bucket = self._stages[layer]
        if scene_type in bucket:
            return bucket[scene_type]
        if "*" in bucket:
            return bucket["*"]
        raise StageNotFound(
            f"Stage layer '{layer}' has no implementation for scene_type='{scene_type}'"
        )

    def pipeline_for(self, config: "PipelineConfig") -> list[Stage]:
        from xasset.pipeline.pipeline import PipelineConfig
        return [self.get(layer, config.scene_type) for layer in config.stages]


def create_registry(
    house: bool = True,
    urban: bool = True,
    wild: bool = False,
    mountain: bool = True,
    ocean: bool = True,
    rural: bool = True,
    desert: bool = True,
) -> StageRegistry:
    """Create and populate StageRegistry with available stages.

    Callers only need to import this function — not individual stages.
    """
    from xasset.pipeline.stages.understand.scene_understand import SceneUnderstandStage
    from xasset.pipeline.stages.surface.stage import SurfaceStage
    from xasset.pipeline.stages.accessory.stage import AccessoryStage
    from xasset.pipeline.stages.stylize.stylize import StylizeStage

    registry = StageRegistry()
    registry.register(SceneUnderstandStage())
    registry.register(SurfaceStage())
    registry.register(AccessoryStage())
    registry.register(StylizeStage())

    if house:
        from xasset.pipeline.stages.geometry.house.mesh_build import MeshBuildStage
        from xasset.pipeline.stages.layout.house.compose import HouseLayoutComposeStage
        registry.register(MeshBuildStage())
        registry.register(HouseLayoutComposeStage())

    if urban:
        # 城市/室外：场景特定的 understand（建筑高度语义）+ geometry
        # （地面 / 体块，无共享墙带）。按 scene_types 分发，不影响其它场景。
        from xasset.pipeline.stages.understand.urban.scene_understand import (
            UrbanUnderstandStage,
        )
        from xasset.pipeline.stages.geometry.urban.mesh_build import (
            UrbanMeshBuildStage,
        )
        registry.register(UrbanUnderstandStage())
        registry.register(UrbanMeshBuildStage())

    if mountain:
        # 山林：场景特定的 understand（海拔语义）+ geometry（地形面，无墙）。
        # 按 scene_types 分发，不影响 house / urban 的分发结果。
        from xasset.pipeline.stages.geometry.mountain.mesh_build import (
            MountainMeshBuildStage,
        )
        from xasset.pipeline.stages.understand.mountain.mountain_understand import (
            MountainUnderstandStage,
        )
        registry.register(MountainUnderstandStage())
        registry.register(MountainMeshBuildStage())

    if ocean:
        # 海洋：场景特定的 understand（水深语义，水下为负）+ geometry（海底面 +
        # 水面 + 边界界壁）。按 scene_types 分发，不影响其它场景。
        from xasset.pipeline.stages.geometry.ocean.mesh_build import (
            OceanMeshBuildStage,
        )
        from xasset.pipeline.stages.understand.ocean.ocean_understand import (
            OceanUnderstandStage,
        )
        registry.register(OceanUnderstandStage())
        registry.register(OceanMeshBuildStage())

    if rural:
        # 乡村：场景特定的 understand（地形起伏语义，高程直接写 low/high）+
        # geometry（地面 / 体块，无共享墙带）。按 scene_types 分发，
        # 不影响其它场景。
        from xasset.pipeline.stages.geometry.rural.mesh_build import (
            RuralMeshBuildStage,
        )
        from xasset.pipeline.stages.understand.rural.scene_understand import (
            RuralUnderstandStage,
        )
        registry.register(RuralUnderstandStage())
        registry.register(RuralMeshBuildStage())

    if desert:
        # 沙漠：场景特定的 understand（沙丘起伏高度语义，相对 low）+
        # geometry（地貌地面面，无墙、无顶板）。按 scene_types 分发，
        # 不影响其它场景。
        from xasset.pipeline.stages.geometry.desert.mesh_build import (
            DesertMeshBuildStage,
        )
        from xasset.pipeline.stages.understand.desert.desert_understand import (
            DesertUnderstandStage,
        )
        registry.register(DesertUnderstandStage())
        registry.register(DesertMeshBuildStage())

    return registry
