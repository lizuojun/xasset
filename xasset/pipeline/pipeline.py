# xasset/pipeline/pipeline.py
"""Pipeline 执行器 —— 按需注入上游产物、强校验阶段产物类型。

契约规范见 docs/stage-io-contract-spec.md。
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field, replace
from typing import Callable

from xasset.pipeline.context import PipelineContext, PipelineInput
from xasset.pipeline.registry import StageRegistry
from xasset.pipeline.stage import (
    StageContractViolation,
    StageDependencyMissing,
    StageInputs,
)
from xasset.scene.classify import SceneClassification, resolve_scene_type


class SceneClassificationError(ValueError):
    """自动场景分类失败或置信度不足（明确拒绝，不静默默认成 house）。"""


@dataclass
class PipelineConfig:
    scene_type: str
    stages: list[str]
    stage_configs: dict[str, dict] = field(default_factory=dict)


class Pipeline:
    def __init__(self, registry: StageRegistry) -> None:
        self._registry = registry

    def run(
        self,
        input: PipelineInput,
        config: PipelineConfig,
        job_id: str | None = None,
    ) -> PipelineContext:
        """按顺序执行所有 Stage，返回 PipelineContext。

        每个 Stage 执行前校验其 requires 声明的上游已产出；执行后强校验
        返回类型与 output_type 一致。任一环节失败即中断并标记 failed。
        """
        ctx = PipelineContext(
            job_id=job_id or str(uuid.uuid4()),
            input=input,
        )
        try:
            for layer in config.stages:
                stage = self._registry.get(layer, config.scene_type)

                # 1) 依赖校验：requires 声明的上游必须已产出
                for dep in getattr(stage, "requires", []):
                    if dep not in ctx.stage_outputs:
                        raise StageDependencyMissing(
                            f"Stage '{stage.name}' 依赖上游 '{dep}'，"
                            f"但该层尚未产出（当前已有: "
                            f"{sorted(ctx.stage_outputs)}）"
                        )

                # 2) 注入：只给声明的上游产物
                declared = getattr(stage, "requires", [])
                inputs = StageInputs(
                    input,
                    {d: ctx.stage_outputs[d] for d in declared},
                )

                # 3) 执行
                output = stage.run(inputs)

                # 4) 输出契约强校验
                expected = getattr(stage, "output_type", None)
                if expected is not None and not isinstance(output, expected):
                    raise StageContractViolation(
                        f"Stage '{stage.name}' 产出类型 {type(output).__name__} "
                        f"与声明的 output_type {expected.__name__} 不符"
                    )

                # 5) 写入
                ctx.stage_outputs[layer] = output

            ctx.status = "done"
        except Exception as exc:
            ctx.status = "failed"
            ctx.error = str(exc)
            raise
        return ctx

    def run_auto(
        self,
        input: PipelineInput,
        stages: list[str],
        *,
        stage_configs: dict[str, dict] | None = None,
        job_id: str | None = None,
        min_confidence: float = 0.0,
        classifier: Callable[..., SceneClassification] | None = None,
    ) -> PipelineContext:
        """统一入口：自动场景分类 → 按场景分发执行。

        - 若 ``input.scene_type`` 已由用户显式给出（非空且非 ``"auto"``），
          以用户为准，不调 LLM 分类。
        - 若为 ``""`` 或 ``"auto"``，调用场景分类器（默认 ``resolve_scene_type``）；
          判不出或置信度低于 ``min_confidence`` 时抛 ``SceneClassificationError``，
          绝不静默默认成 ``"house"``。
        """
        raw_scene = (input.scene_type or "").strip()
        user_scene = None if raw_scene.lower() in ("", "auto") else raw_scene

        fn = classifier or resolve_scene_type
        cls = fn(
            user_scene_type=user_scene,
            image=input.image_url,
            text=input.text_description,
        )
        if not cls.ok:
            raise SceneClassificationError(
                f"无法确定场景类型：{cls.reason or '分类器未返回有效场景'}"
            )
        if cls.source != "user" and cls.confidence < min_confidence:
            raise SceneClassificationError(
                f"场景分类置信度过低：{cls.scene_type} "
                f"({cls.confidence:.2f} < {min_confidence:.2f})，请用户显式指定 scene_type"
            )

        resolved_input = (
            input if input.scene_type == cls.scene_type
            else replace(input, scene_type=cls.scene_type)
        )
        config = PipelineConfig(
            scene_type=cls.scene_type,
            stages=list(stages),
            stage_configs=dict(stage_configs or {}),
        )
        ctx = self.run(resolved_input, config, job_id=job_id)
        ctx.classification = cls
        return ctx
