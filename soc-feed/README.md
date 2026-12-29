# UniXNU-sm8850-common (reconstructed minimal feed)

Minimal SM8850 (Snapdragon 8 Elite Gen 5, canoe/kaanapali) SoC feed used by
`Lolip-Box/UniXNU-iceland-12g` for the OnePlus Pad 3 Pro (OPD2513) 12GB+256GB build.

Reconstructed from public sources:

- `Sunshineix/UniXNU-sm8850-common` — SoC skeleton (`soc.toml`, `configs/sm8850.config`,
  `dts/sm8850.dtsi`, `patches/xnu/platform-power.patch`)
- `UniXNU/UniXNU-sm8550-common` — official feed layout and the `patches/xnu-12377`
  series convention (`sheng-platform-power.patch`, `native-smp-secondary.patch`)

The device repository (`Lolip-Box/UniXNU-iceland-12g`) carries the board-specific
drivers, device tree and patches; this feed only supplies the SoC-level config,
device-tree include and the two xnu-12377 patches referenced by `board.toml`
(`soc:patches/xnu-12377/series`).

If you have the original `UniXNU-sm8850-common` from the 12GB+256GB adaptation,
prefer that one and point the workflow input `soc_repo` at it.
