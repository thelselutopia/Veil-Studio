// Run with node --test tests/test_v21_ik.mjs (Node 22.15+).
import assert from 'node:assert/strict'
import { registerHooks } from 'node:module'
import test from 'node:test'

// Resolve the viewer's browser import map without installing a second copy of Three.
registerHooks({
  resolve(specifier, context, next) {
    if (specifier !== 'three') return next(specifier, context)
    return { shortCircuit: true, url: new URL('../viewer/vendor/three.module.min.js', import.meta.url).href }
  },
})
const { LIMBS, solveTwoBoneIK } = await import('../viewer/ik_solver.js')
const { Vector3 } = await import('three')

for (const limb of Object.keys(LIMBS)) {
  test(limb + ' extends toward an extreme finite target', () => {
    const root = new Vector3()
    const result = solveTwoBoneIK({
      limb, root, mid: new Vector3(0, -1, 0), end: new Vector3(0, -2, 0), target: new Vector3(1e200, 0, 0),
    })
    assert.ok(Math.abs(result.end.distanceTo(root) - 1.998) < 1e-9)
    assert.ok(result.end.x > 1.997)
    assert.equal(Object.keys(result.rotations).length, 2)
    for (const angles of Object.values(result.rotations)) {
      assert.equal(angles.length, 3)
      assert.ok(angles.every(a => Number.isFinite(a) && Math.abs(a) <= 180))
    }
  })
}
