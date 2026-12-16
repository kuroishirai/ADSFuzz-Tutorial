// adsfuzz: per-run weather / time-of-day for AWSIM (fuzz target "environment", slide 12).
// Copied into Assets/Awsim/Scripts/Common/ by scripts/build_awsim.sh.
//
// Reads environment variables once the scene is loaded; anything unset keeps the scene default.
//   ADSFUZZ_SUN_ELEVATION        deg, <0 = sun below the horizon (night)
//   ADSFUZZ_SUN_AZIMUTH          deg (0 = +z/north in Unity world, clockwise)
//   ADSFUZZ_SUN_INTENSITY_SCALE  multiplier on the directional light intensity
//   ADSFUZZ_FOG_VISIBILITY       m, HDRP Fog "mean free path" (smaller = thicker fog)
//   ADSFUZZ_EXPOSURE_BIAS        EV, camera over/under exposure (HDRP ColorAdjustments.postExposure)
//   ADSFUZZ_RAIN_RATE            mm/h, rain (0 / unset = dry)
//
// Rain is an approximation (RGL's physical rain model needs a commercial RGL extension):
//   cameras : falling streaks in front of every camera, wet (glossy) road materials,
//             darker sky, visibility 4000 * R^-0.7 m (R = 10 mm/h -> ~800 m)
//   LiDAR   : every 0.1 s a fresh random share 0.015 * R^0.7 of the beams return nothing
//             (R = 10 -> 7.5 %, R = 50 -> 23 %), range noise +3 mm per mm/h
using System.Collections.Generic;
using System.Globalization;
using System.Reflection;
using UnityEngine;
using UnityEngine.Rendering;
using UnityEngine.Rendering.HighDefinition;

namespace Awsim.Common
{
    public static class AdsfuzzEnvironment
    {
        static bool TryEnv(string name, out float v)
        {
            v = 0f;
            var s = System.Environment.GetEnvironmentVariable(name);
            return !string.IsNullOrEmpty(s) &&
                   float.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out v);
        }

        public static float RainVisibility(float rate) => 4000f * Mathf.Pow(Mathf.Max(rate, 0.1f), -0.7f);
        public static float RainBeamLoss(float rate) => Mathf.Clamp(0.015f * Mathf.Pow(rate, 0.7f), 0f, 0.5f);

        [RuntimeInitializeOnLoadMethod(RuntimeInitializeLoadType.AfterSceneLoad)]
        static void Apply()
        {
            bool hasEl = TryEnv("ADSFUZZ_SUN_ELEVATION", out var el);
            bool hasAz = TryEnv("ADSFUZZ_SUN_AZIMUTH", out var az);
            bool hasSc = TryEnv("ADSFUZZ_SUN_INTENSITY_SCALE", out var sc);
            bool hasFog = TryEnv("ADSFUZZ_FOG_VISIBILITY", out var fogM);
            bool hasEv = TryEnv("ADSFUZZ_EXPOSURE_BIAS", out var ev);
            bool rain = TryEnv("ADSFUZZ_RAIN_RATE", out var rate) && rate > 0f;
            if (!(hasEl || hasAz || hasSc || hasFog || hasEv || rain)) return;

            // overcast sky while it rains
            float rainDim = rain ? Mathf.Clamp(1f - 0.15f * Mathf.Sqrt(rate), 0.3f, 1f) : 1f;
            foreach (var light in Object.FindObjectsByType<Light>(FindObjectsSortMode.None))
            {
                if (light.type != LightType.Directional) continue;
                var e = light.transform.eulerAngles;
                light.transform.rotation = Quaternion.Euler(hasEl ? el : e.x, hasAz ? az : e.y, e.z);
                if (hasSc) light.intensity *= Mathf.Max(0f, sc);
                light.intensity *= rainDim;
                // sun below the horizon: no direct light at all
                if (hasEl && el < 0f) light.intensity = 0f;
                Debug.Log($"[adsfuzz.env] sun {light.name}: rot={light.transform.eulerAngles} intensity={light.intensity}");
            }

            // rain shortens the visibility on top of any fog
            if (rain)
            {
                float v = RainVisibility(rate);
                fogM = hasFog ? Mathf.Min(fogM, v) : v;
                hasFog = true;
            }
            foreach (var vol in Object.FindObjectsByType<Volume>(FindObjectsSortMode.None))
            {
                if (!vol.isGlobal) continue;
                var profile = vol.profile;  // instantiated copy: scene asset stays untouched
                if (profile == null) continue;
                if (hasFog)
                {
                    // Add<T>(false): only the parameters set below are overridden; the rest keep the
                    // scene / HDRP defaults (Add<T>(true) would force e.g. Exposure to Fixed 0 EV)
                    if (!profile.TryGet<Fog>(out var fog)) fog = profile.Add<Fog>(false);
                    fog.active = true;
                    fog.enabled.Override(true);
                    fog.meanFreePath.Override(Mathf.Max(1f, fogM));
                    Debug.Log($"[adsfuzz.env] fog meanFreePath={fogM} m on {vol.name}");
                }
                // brightness: HDRP Exposure.compensation is ignored in Fixed exposure mode (the
                // AWSIM scene), so darken / brighten with ColorAdjustments.postExposure, which works
                // in every mode. Night: the sky still lights the scene when the sun is off, so the
                // whole image is darkened by the sun elevation (+6 deg -> 0 EV, -6 deg -> -3 EV; deeper would also black out the lit signal lamps).
                float night = hasEl ? -3f * Mathf.Clamp01((6f - el) / 12f) : 0f;
                float post = (hasEv ? ev : 0f) + night;
                if (hasEv || night < 0f)
                {
                    if (!profile.TryGet<ColorAdjustments>(out var ca)) ca = profile.Add<ColorAdjustments>(false);
                    ca.active = true;
                    ca.postExposure.Override(post);
                    Debug.Log($"[adsfuzz.env] post exposure={post:F2} EV (bias {(hasEv ? ev : 0f):F2}, night {night:F2}) on {vol.name}");
                }
            }

            if (rain)
            {
                WetRoads(rate);
                var go = new GameObject("adsfuzz_rain");
                Object.DontDestroyOnLoad(go);
                go.AddComponent<AdsfuzzRain>().rate = rate;
                Debug.Log($"[adsfuzz.env] rain {rate} mm/h: visibility={RainVisibility(rate):F0} m " +
                          $"sky x{rainDim:F2} lidar beam loss={RainBeamLoss(rate):P1}");
            }
        }

        // glossy, darker road surfaces (wet asphalt reflects the sky and lights)
        static void WetRoads(float rate)
        {
            float wet = Mathf.Clamp01(rate / 10f);
            string[] keys = { "road", "asphalt", "street", "lane", "ground", "sidewalk", "crosswalk", "pavement" };
            var done = new HashSet<Material>();
            foreach (var r in Object.FindObjectsByType<Renderer>(FindObjectsSortMode.None))
            {
                foreach (var m in r.sharedMaterials)
                {
                    if (m == null || done.Contains(m)) continue;
                    string n = (m.name + " " + r.gameObject.name).ToLowerInvariant();
                    bool hit = false;
                    foreach (var k in keys) if (n.Contains(k)) { hit = true; break; }
                    if (!hit) continue;
                    done.Add(m);
                    if (m.HasProperty("_Smoothness"))
                        m.SetFloat("_Smoothness", Mathf.Lerp(m.GetFloat("_Smoothness"), 0.85f, wet));
                    if (m.HasProperty("_BaseColor"))
                        m.SetColor("_BaseColor", m.GetColor("_BaseColor") * Mathf.Lerp(1f, 0.6f, wet));
                }
            }
            Debug.Log($"[adsfuzz.env] wet road materials: {done.Count}");
        }
    }

    // Runs while it rains: attaches streaks to cameras and thins the LiDAR beams.
    public class AdsfuzzRain : MonoBehaviour
    {
        public float rate;
        const string RaytraceNode = "LIDAR_RAYTRACE";
        static readonly FieldInfo GraphField =
            typeof(RGLUnityPlugin.LidarSensor).GetField("rglGraphLidar", BindingFlags.NonPublic | BindingFlags.Instance);

        readonly HashSet<Camera> cams = new HashSet<Camera>();
        readonly Dictionary<RGLUnityPlugin.LidarSensor, sbyte[]> lidars = new Dictionary<RGLUnityPlugin.LidarSensor, sbyte[]>();
        readonly List<Transform> streaks = new List<Transform>();
        Material streakMat;
        float nextScan, nextMask;
        System.Random rng = new System.Random(12345);

        void Update()
        {
            if (Time.time >= nextScan)
            {
                nextScan = Time.time + 2f;  // sensors may be spawned after the scene loads
                // sensor cameras are disabled and rendered by hand (CameraSensor.DoRender),
                // possibly under inactive objects: include those as well
                foreach (var c in Object.FindObjectsByType<Camera>(FindObjectsInactive.Include, FindObjectsSortMode.None))
                    if (cams.Add(c)) AddStreaks(c);
                foreach (var l in Object.FindObjectsByType<RGLUnityPlugin.LidarSensor>(FindObjectsSortMode.None))
                    if (!lidars.ContainsKey(l)) SetupLidar(l);
            }
            foreach (var t in streaks)
                if (t != null) t.rotation = Quaternion.LookRotation(Vector3.down, t.parent ? t.parent.forward : Vector3.forward);
            if (Time.time >= nextMask)
            {
                nextMask = Time.time + 0.1f;
                float loss = AdsfuzzEnvironment.RainBeamLoss(rate);
                foreach (var kv in lidars)
                {
                    if (kv.Key == null) continue;
                    var graph = GraphField?.GetValue(kv.Key) as RGLUnityPlugin.RGLNodeSequence;
                    if (graph == null) continue;
                    var mask = kv.Value;
                    for (int i = 0; i < mask.Length; i++) mask[i] = (sbyte)(rng.NextDouble() < loss ? 0 : 1);
                    try { graph.ApplyLidarOutputRestriction(RaytraceNode, mask); }
                    catch (System.Exception e) { Debug.LogWarning($"[adsfuzz.env] rain mask: {e.Message}"); }
                }
            }
        }

        void SetupLidar(RGLUnityPlugin.LidarSensor l)
        {
            var cfg = l.configuration;
            var n = cfg.noiseParams;
            n.distanceNoiseStDevBase += 0.003f * rate;
            cfg.noiseParams = n;
            l.applyDistanceGaussianNoise = true;
            l.OnValidate();
            lidars[l] = new sbyte[cfg.PointCloudSize];
            Debug.Log($"[adsfuzz.env] rain on lidar {l.name}: rays={cfg.PointCloudSize} " +
                      $"range noise={n.distanceNoiseStDevBase:F3} m beam loss={AdsfuzzEnvironment.RainBeamLoss(rate):P1}");
        }

        void AddStreaks(Camera cam)
        {
            if (streakMat == null)
            {
                var sh = Shader.Find("HDRP/Unlit") ?? Shader.Find("HDRP/Lit");
                if (sh == null) { Debug.LogWarning("[adsfuzz.env] rain: no HDRP shader for streaks"); return; }
                streakMat = new Material(sh);
                var col = new Color(0.75f, 0.78f, 0.82f, 1f);
                if (streakMat.HasProperty("_UnlitColor")) streakMat.SetColor("_UnlitColor", col);
                if (streakMat.HasProperty("_BaseColor")) streakMat.SetColor("_BaseColor", col);
            }
            var go = new GameObject("adsfuzz_rain_streaks");
            go.transform.SetParent(cam.transform, false);
            go.transform.localPosition = new Vector3(0f, 6f, 10f);
            var ps = go.AddComponent<ParticleSystem>();
            ps.Stop(true, ParticleSystemStopBehavior.StopEmittingAndClear);
            var main = ps.main;
            main.loop = true;
            main.duration = 1f;
            main.startLifetime = 1.0f;
            main.startSpeed = 9f;                     // terminal velocity of rain drops
            main.startSize = 0.012f;
            main.maxParticles = 30000;
            main.simulationSpace = ParticleSystemSimulationSpace.World;
            var em = ps.emission;
            em.rateOverTime = 600f * Mathf.Sqrt(rate);
            var shape = ps.shape;
            shape.shapeType = ParticleSystemShapeType.Box;
            shape.scale = new Vector3(20f, 20f, 0.1f);  // emits along local +z (= down)
            var pr = go.GetComponent<ParticleSystemRenderer>();
            pr.renderMode = ParticleSystemRenderMode.Stretch;
            pr.velocityScale = 0.04f;
            pr.lengthScale = 1f;
            pr.sharedMaterial = streakMat;
            pr.shadowCastingMode = ShadowCastingMode.Off;
            ps.Play();
            streaks.Add(go.transform);
            Debug.Log($"[adsfuzz.env] rain streaks on camera {cam.transform.parent?.name}/{cam.name}");
        }
    }
}
