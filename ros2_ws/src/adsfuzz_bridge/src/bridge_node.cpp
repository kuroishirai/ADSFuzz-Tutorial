// adsfuzz_bridge: Scenic <-> scenario_simulator_v2 bridge.
//
// A ROS 2 node owning a traffic_simulator::API instance (exactly like
// openscenario_interpreter / cpp_mock_scenarios do) and exposing a small
// JSON-over-ZeroMQ (REQ/REP) protocol to the Python Scenic interface.
// The protocol is documented in adsfuzz/bridge/base.py.
//
//   Scenic (python) --zmq/json--> adsfuzz_bridge --traffic_simulator API--> SS2
//                                                   |--zmq/proto--> simple_sensor_simulator | AWSIM
//                                                   `--concealer--> Autoware (ego)
//
// Poses on the wire are bounding-box CENTRES in the map frame, yaw from +x.
// SS2 entity poses are the entity reference point (rear axle for vehicles);
// the bounding box centre offset is applied in both directions here.

#include <zmq.h>

#include <ament_index_cpp/get_package_share_directory.hpp>
#include <chrono>
#include <cmath>
#include <limits>
#include <memory>
#include <nlohmann/json.hpp>
#include <optional>
#include <rclcpp/rclcpp.hpp>
#include <set>
#include <string>
#include <thread>
#include <traffic_simulator/api/api.hpp>
#include <traffic_simulator/helper/helper.hpp>
#include <traffic_simulator_msgs/msg/misc_object_parameters.hpp>
#include <traffic_simulator_msgs/msg/pedestrian_parameters.hpp>
#include <traffic_simulator_msgs/msg/polyline_trajectory.hpp>
#include <traffic_simulator_msgs/msg/vehicle_parameters.hpp>
#include <unordered_map>
#include <vector>

using json = nlohmann::json;
using EntityType = traffic_simulator_msgs::msg::EntityType;
using EntitySubtype = traffic_simulator_msgs::msg::EntitySubtype;

namespace adsfuzz
{
static constexpr const char * kProtocolVersion = "1";

static double yawOf(const geometry_msgs::msg::Quaternion & q)
{
  return std::atan2(2.0 * (q.w * q.z + q.x * q.y), 1.0 - 2.0 * (q.y * q.y + q.z * q.z));
}

static geometry_msgs::msg::Pose makePose(double x, double y, double z, double yaw)
{
  return traffic_simulator::helper::constructPose(x, y, z, 0.0, 0.0, yaw);
}

static uint8_t subtypeOf(const std::string & s, uint8_t fallback)
{
  static const std::unordered_map<std::string, uint8_t> table = {
    {"CAR", EntitySubtype::CAR},           {"TRUCK", EntitySubtype::TRUCK},
    {"BUS", EntitySubtype::BUS},           {"TRAILER", EntitySubtype::TRAILER},
    {"MOTORCYCLE", EntitySubtype::MOTORCYCLE}, {"BICYCLE", EntitySubtype::BICYCLE},
    {"PEDESTRIAN", EntitySubtype::PEDESTRIAN}, {"UNKNOWN", EntitySubtype::UNKNOWN},
  };
  auto it = table.find(s);
  return it == table.end() ? fallback : it->second;
}

class BridgeNode : public rclcpp::Node
{
public:
  explicit BridgeNode(const rclcpp::NodeOptions & options)
  : rclcpp::Node("adsfuzz_bridge", options),
    api_(
      this, makeConfiguration(), declare_parameter<double>("global_real_time_factor", 1.0),
      declare_parameter<double>("global_frame_rate", 20.0))
  {
    bridge_port_ = declare_parameter<int>("bridge_port", 7777);
    attach_sensors_ = declare_parameter<bool>("attach_sensors", true);
    attach_tl_detector_ = declare_parameter<bool>("attach_traffic_light_detector", true);
    real_time_factor_ = get_parameter("global_real_time_factor").as_double();
    step_time_ = 1.0 / get_parameter("global_frame_rate").as_double();
    traffic_simulator::lanelet_pose::CanonicalizedLaneletPose::setConsiderPoseByRoadSlope([&]() {
      if (not has_parameter("consider_pose_by_road_slope")) {
        declare_parameter("consider_pose_by_road_slope", false);
      }
      return get_parameter("consider_pose_by_road_slope").as_bool();
    }());

    ctx_ = zmq_ctx_new();
    sock_ = zmq_socket(ctx_, ZMQ_REP);
    const std::string ep = "tcp://*:" + std::to_string(bridge_port_);
    if (zmq_bind(sock_, ep.c_str()) != 0) {
      throw std::runtime_error("adsfuzz_bridge: cannot bind " + ep);
    }
    RCLCPP_INFO_STREAM(get_logger(), "adsfuzz_bridge listening on " << ep);
    last_update_ = std::chrono::steady_clock::now();
    timer_ = create_wall_timer(std::chrono::milliseconds(1), [this]() { poll(); });

    // Autoware >= 2.x planning_simulator runs dummy_traffic_light_publisher, which owns
    // /perception/traffic_light_recognition/traffic_signals and only passes through what
    // arrives on /simulator/input/traffic_signals (otherwise it publishes an EMPTY array).
    // SS2's pseudo detector publishes on .../internal/traffic_signals, so without this relay
    // Autoware never sees any signal and drives through red lights.
    if (declare_parameter<bool>("relay_traffic_signals", true) && attach_tl_detector_) {
      const std::string type = "autoware_perception_msgs/msg/TrafficLightGroupArray";
      tl_relay_pub_ = create_generic_publisher("/simulator/input/traffic_signals", type,
                                               rclcpp::QoS(10));
      tl_relay_sub_ = create_generic_subscription(
        "/perception/traffic_light_recognition/internal/traffic_signals", type, rclcpp::QoS(10),
        [this](std::shared_ptr<rclcpp::SerializedMessage> msg) { tl_relay_pub_->publish(*msg); });
    }
  }

  ~BridgeNode() override
  {
    if (sock_) zmq_close(sock_);
    if (ctx_) zmq_ctx_term(ctx_);
  }

private:
  traffic_simulator::Configuration makeConfiguration()
  {
    const auto map_path = declare_parameter<std::string>("map_path", "");
    const auto lanelet2_map_file =
      declare_parameter<std::string>("lanelet2_map_file", "lanelet2_map.osm");
    traffic_simulator::Configuration configuration(map_path, lanelet2_map_file, "adsfuzz", {});
    configuration.verbose = false;
    return configuration;
  }

  // ------------------------------------------------------------------ IO
  void poll()
  {
    zmq_pollitem_t items[] = {{sock_, 0, ZMQ_POLLIN, 0}};
    if (zmq_poll(items, 1, 0) <= 0 || !(items[0].revents & ZMQ_POLLIN)) return;
    zmq_msg_t msg;
    zmq_msg_init(&msg);
    if (zmq_msg_recv(&msg, sock_, 0) < 0) {
      zmq_msg_close(&msg);
      return;
    }
    std::string request(static_cast<char *>(zmq_msg_data(&msg)), zmq_msg_size(&msg));
    zmq_msg_close(&msg);

    json reply;
    bool shutdown_after = false;
    try {
      const json req = json::parse(request);
      const std::string op = req.value("op", "");
      if (op == "hello") {
        reply = {{"ok", true}, {"backend", "ss2"}, {"version", kProtocolVersion}};
      } else if (op == "spawn") {
        reply = onSpawn(req);
      } else if (op == "ego_route") {
        reply = onEgoRoute(req);
      } else if (op == "engage") {
        reply = onEngage(req);
      } else if (op == "start_npc_logic") {
        if (!api_.isNpcLogicStarted()) api_.startNpcLogic();
        reply = {{"ok", true}};
      } else if (op == "step") {
        reply = onStep(req);
      } else if (op == "close") {
        reply = {{"ok", true}};
        shutdown_after = true;
      } else {
        reply = {{"ok", false}, {"error", "unknown op " + op}};
      }
    } catch (const std::exception & e) {
      RCLCPP_ERROR_STREAM(get_logger(), "request failed: " << e.what());
      reply = {{"ok", false}, {"error", e.what()}};
    }
    const std::string out = reply.dump();
    zmq_send(sock_, out.data(), out.size(), 0);
    if (shutdown_after) {
      RCLCPP_INFO(get_logger(), "close requested; shutting down");
      timer_->cancel();
      rclcpp::shutdown();
    }
  }

  // --------------------------------------------------------- frame pacing
  void updateFramePaced()
  {
    // Keep simulation time locked to wall-clock time.  Autoware runs on wall-clock time
    // (use_sim_time:=false) while AWSIM stamps sensor data with simulation time, so any
    // drift shows up as growing sensor latency (EKF "topic is delay" -> MRM).  We therefore
    // pace against an ABSOLUTE schedule (t0 + n * period) instead of "last frame + period",
    // which would accumulate the per-frame processing overhead.
    const auto period = std::chrono::duration_cast<std::chrono::steady_clock::duration>(
      std::chrono::duration<double>(step_time_ / std::max(1e-3, real_time_factor_)));
    if (!schedule_started_) {
      schedule_origin_ = std::chrono::steady_clock::now();
      frames_since_origin_ = 0;
      schedule_started_ = true;
    }
    ++frames_since_origin_;
    const auto due = schedule_origin_ + period * frames_since_origin_;
    const auto now = std::chrono::steady_clock::now();
    if (now < due) {
      std::this_thread::sleep_until(due);
    } else if (now - due > period * 20) {
      // fell far behind (e.g. a slow request): re-anchor instead of busy catching up
      schedule_origin_ = now;
      frames_since_origin_ = 0;
      ++schedule_resets_;
    }
    last_update_ = std::chrono::steady_clock::now();
    api_.updateFrame();
  }

  // ------------------------------------------------------------ spawn
  template <typename Params>
  void fillBox(Params & p, const json & dims, double center_x, double center_z)
  {
    p.bounding_box.center.x = center_x;
    p.bounding_box.center.y = 0.0;
    p.bounding_box.center.z = center_z;
    p.bounding_box.dimensions.x = dims.value("length", 4.5);
    p.bounding_box.dimensions.y = dims.value("width", 2.0);
    p.bounding_box.dimensions.z = dims.value("height", 1.8);
  }

  traffic_simulator_msgs::msg::VehicleParameters vehicleParams(
    const json & req, bool ego, double & center_x)
  {
    traffic_simulator_msgs::msg::VehicleParameters p;
    const json dims = req.value("dims", json::object());
    const double L = dims.value("length", 4.5);
    p.name = req.value("model3d", std::string("vehicle"));
    if (p.name.empty()) p.name = "vehicle";
    p.subtype.value = subtypeOf(req.value("subtype", std::string("CAR")), EntitySubtype::CAR);
    p.performance.max_speed = 69.444;
    p.performance.max_acceleration = ego ? 3.0 : 200.0;
    p.performance.max_deceleration = ego ? 10.0 : 10.0;
    // reference point = rear axle; place the box centre in front of it
    const double wheel_base = std::max(1.0, 0.6 * L);
    center_x = req.value("center_offset_x", wheel_base / 2.0);
    fillBox(p, dims, center_x, dims.value("height", 1.8) / 2.0);
    p.axles.front_axle.max_steering = 0.5;
    p.axles.front_axle.wheel_diameter = 0.6;
    p.axles.front_axle.track_width = std::max(0.5, dims.value("width", 2.0) - 0.3);
    p.axles.front_axle.position_x = wheel_base;
    p.axles.front_axle.position_z = 0.3;
    p.axles.rear_axle.max_steering = 0.0;
    p.axles.rear_axle.wheel_diameter = 0.6;
    p.axles.rear_axle.track_width = p.axles.front_axle.track_width;
    p.axles.rear_axle.position_x = 0.0;
    p.axles.rear_axle.position_z = 0.3;
    return p;
  }

  // centre (wire) -> reference point (SS2)
  geometry_msgs::msg::Pose toReference(const json & pose, double center_x)
  {
    const double yaw = pose.at("yaw").get<double>();
    const double x = pose.at("x").get<double>() - center_x * std::cos(yaw);
    const double y = pose.at("y").get<double>() - center_x * std::sin(yaw);
    return makePose(x, y, pose.value("z", 0.0), yaw);
  }

  template <typename Params>
  traffic_simulator::entity::EntityBase & spawnAt(
    const std::string & name, const geometry_msgs::msg::Pose & ref_pose, const Params & params,
    bool include_crosswalk, const std::string & behavior, const std::string & model3d)
  {
    if (auto lp = traffic_simulator::pose::toCanonicalizedLaneletPose(
          ref_pose, params.bounding_box, include_crosswalk, 2.0)) {
      return api_.spawn(name, lp.value(), params, behavior, model3d);
    }
    RCLCPP_WARN_STREAM(get_logger(), name << ": not on a lanelet, spawning by map pose");
    return api_.spawn(name, ref_pose, params, behavior, model3d);
  }

  json onSpawn(const json & req)
  {
    const std::string name = req.at("name");
    const std::string kind = req.at("kind");
    const std::string model3d = req.value("model3d", std::string(""));
    const json dims = req.value("dims", json::object());
    const double speed = req.value("speed", 0.0);

    if (kind == "ego") {
      double cx = 0.0;
      auto params = vehicleParams(req, true, cx);
      center_x_[name] = cx;
      const auto ref = toReference(req.at("pose"), cx);
      api_.updateFrame();
      std::this_thread::sleep_for(std::chrono::duration<double>(step_time_));
      spawnAt(name, ref, params, false, traffic_simulator::VehicleBehavior::autoware(), model3d);
      auto & ego = api_.getEgoEntity(name);
      ego.setParameter<bool>("allow_goal_modification", true);
      attachEgoSensors(name, req.value("sensor", json::object()));
      ego_name_ = name;
    } else if (kind == "vehicle") {
      double cx = 0.0;
      auto params = vehicleParams(req, false, cx);
      center_x_[name] = cx;
      auto & e = spawnAt(name, toReference(req.at("pose"), cx), params, false, "", model3d);
      e.setLinearVelocity(speed);
      e.requestSpeedChange(speed, true);
    } else if (kind == "pedestrian") {
      traffic_simulator_msgs::msg::PedestrianParameters p;
      p.name = model3d.empty() ? "pedestrian" : model3d;
      p.subtype.value = EntitySubtype::PEDESTRIAN;
      fillBox(p, dims, 0.0, dims.value("height", 1.8) / 2.0);
      center_x_[name] = 0.0;
      auto & e = spawnAt(name, toReference(req.at("pose"), 0.0), p, true, "", model3d);
      e.setLinearVelocity(speed);
      e.requestSpeedChange(speed, true);
    } else {
      traffic_simulator_msgs::msg::MiscObjectParameters p;
      p.name = model3d.empty() ? "obstacle" : model3d;
      p.subtype.value = subtypeOf(req.value("subtype", std::string("UNKNOWN")), EntitySubtype::UNKNOWN);
      fillBox(p, dims, 0.0, dims.value("height", 1.0) / 2.0);
      center_x_[name] = 0.0;
      api_.spawn(name, toReference(req.at("pose"), 0.0), p, "", model3d);
    }
    names_.push_back(name);
    return {{"ok", true}};
  }

  void attachEgoSensors(const std::string & name, const json & s)
  {
    const auto arch = api_.getROS2Parameter<std::string>("architecture_type", "awf/universe/20240605");
    if (attach_sensors_) {
      simulation_api_schema::ImuSensorConfiguration imu;
      imu.set_entity(name);
      imu.set_frame_id("base_link");
      imu.set_add_gravity(true);
      imu.set_use_seed(true);
      imu.set_seed(0);
      // Sensor configuration knobs (fuzzable, `sensors` target): IMU noise, LiDAR channels
      const double imu_noise = s.value("imu_noise", 0.01);
      imu.set_noise_standard_deviation_orientation(imu_noise);
      imu.set_noise_standard_deviation_twist(imu_noise);
      imu.set_noise_standard_deviation_acceleration(imu_noise);
      api_.attachImuSensor(name, imu);

      simulation_api_schema::LidarConfiguration lidar;
      lidar.set_architecture_type(arch);
      lidar.set_entity(name);
      lidar.set_horizontal_resolution(s.value("lidar_hres_deg", 1.0) * M_PI / 180.0);
      lidar.set_lidar_sensor_delay(s.value("lidar_delay", 0.0));
      lidar.set_scan_duration(0.1);
      const int channels = std::max(1, s.value("lidar_channels", 16));
      const double vfov = 30.0 * M_PI / 180.0;
      for (int i = 0; i < channels; ++i) lidar.add_vertical_angles(vfov / 2 - vfov / channels * i);
      api_.attachLidarSensor(lidar);

      // Perception fault knobs (fuzzable): miss probability, position noise, delay, range
      simulation_api_schema::DetectionSensorConfiguration det;
      det.set_architecture_type(arch);
      det.set_entity(name);
      det.set_detect_all_objects_in_range(s.value("clairvoyant", false));
      det.set_object_recognition_delay(s.value("detection_delay", 0.0));
      det.set_pos_noise_stddev(s.value("position_noise_stddev", 0.0));
      det.set_probability_of_lost(s.value("probability_of_lost", 0.0));
      det.set_random_seed(s.value("random_seed", 0));
      det.set_range(s.value("detection_range", 300.0));
      det.set_object_recognition_ground_truth_delay(s.value("ground_truth_delay", 0.0));
      det.set_update_duration(0.1);
      api_.attachDetectionSensor(det);

      simulation_api_schema::OccupancyGridSensorConfiguration og;
      og.set_architecture_type(arch);
      og.set_entity(name);
      og.set_filter_by_range(s.value("clairvoyant", false));
      og.set_height(200);
      og.set_range(300);
      og.set_resolution(0.5);
      og.set_update_duration(0.1);
      og.set_width(200);
      api_.attachOccupancyGridSensor(og);
    }
    if (attach_tl_detector_) {
      simulation_api_schema::PseudoTrafficLightDetectorConfiguration tl;
      tl.set_architecture_type(arch);
      api_.attachPseudoTrafficLightDetector(tl);
    }
  }

  // ------------------------------------------------------------ ego
  json onEgoRoute(const json & req)
  {
    if (ego_name_.empty()) return {{"ok", false}, {"error", "ego not spawned"}};
    std::vector<geometry_msgs::msg::Pose> goals;
    for (const auto & g : req.at("goals")) {
      goals.push_back(toReference(g, center_x_[ego_name_]));
    }
    traffic_simulator::RouteOption option;
    option.allow_goal_modification = true;
    api_.getEgoEntity(ego_name_).requestAssignRoute(goals, option);
    return {{"ok", true}};
  }

  json onEngage(const json & req)
  {
    if (ego_name_.empty()) return {{"ok", false}, {"error", "ego not spawned"}};
    const double timeout = req.value("timeout", 300.0);
    const auto t0 = std::chrono::steady_clock::now();
    auto & ego = api_.getEgoEntity(ego_name_);
    // Autoware velocity limit (external limit; it cannot exceed the planning max_vel ceiling,
    // which the image raises from Autoware's default 4.17 m/s to 16.67 m/s).
    if (req.contains("max_speed") && req.at("max_speed").is_number()) {
      ego.setVelocityLimit(req.at("max_speed").get<double>());
    }
    while (!ego.isEngaged()) {
      const double elapsed =
        std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
      if (elapsed > timeout) {
        return {{"ok", false}, {"error", "engage timeout"}, {"elapsed", elapsed}};
      }
      if (ego.isEngageable()) ego.engage();
      api_.updateFrame();
      std::this_thread::sleep_for(std::chrono::duration<double>(step_time_));
    }
    const double elapsed =
      std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    last_update_ = std::chrono::steady_clock::now();
    schedule_started_ = false;  // start the real-time schedule after engaging
    return {{"ok", true}, {"elapsed", elapsed}};
  }

  // ------------------------------------------------------------ commands
  void applyCommand(const json & c)
  {
    const std::string type = c.at("type");
    if (type == "signal") {
      const auto id = c.at("signal_id").get<lanelet::Id>();
      const std::string state = c.at("state");
      using Color = traffic_simulator::TrafficLight::Color;
      Color color = Color::green;
      if (state.find("red") != std::string::npos) color = Color::red;
      else if (state.find("yellow") != std::string::npos || state.find("amber") != std::string::npos)
        color = Color::yellow;
      try {
        // setTrafficLightsColor() only *adds* a bulb: clear first, or green+red stay lit
        auto lights = api_.getConventionalTrafficLights();
        lights->clearTrafficLightsState(id);
        lights->setTrafficLightsColor(id, color);
      } catch (const std::exception & e) {
        RCLCPP_WARN_STREAM(get_logger(), "signal " << id << ": " << e.what());
      }
      return;
    }
    const std::string name = c.value("entity", std::string(""));
    if (!api_.isEntityExist(name)) return;
    auto & e = api_.getEntity(name);
    const double cx = center_x_.count(name) ? center_x_[name] : 0.0;
    if (on_trajectory_.count(name) && type != "follow_trajectory" && type != "accel") {
      const bool stopping = type == "stop" || type == "despawn" ||
                            (type == "speed" && c.at("target").get<double>() < 0.5);
      const bool replaces = type == "follow_lane" || type == "lane_change" || type == "drive_to" ||
                            type == "drive_straight" || type == "set_pose";
      if (stopping || replaces) {
        e.cancelRequest();
        on_trajectory_.erase(name);
      }
    }
    if (type == "follow_trajectory") {
      const double v = c.contains("speed") && !c["speed"].is_null() ? c["speed"].get<double>() : 1.0;
      if (v < 0.5) {  // following a path at ~0 m/s crashes SS2's controller: just stand still
        if (on_trajectory_.erase(name)) e.cancelRequest();
        e.requestSpeedChange(0.0, true);
        return;
      }
    }
    if (type == "speed") {
      const double target = c.at("target").get<double>();
      const bool continuous = c.value("continuous", true);
      if (!continuous) e.setLinearVelocity(target);
      e.requestSpeedChange(target, true);
    } else if (type == "accel") {
      e.setLinearAcceleration(c.at("value").get<double>());
    } else if (type == "follow_lane") {
      e.cancelRequest();
    } else if (type == "lane_change") {
      const std::string d = c.value("direction", std::string("left"));
      e.requestLaneChange(
        d == "left" ? traffic_simulator::lane_change::Direction::LEFT
                    : traffic_simulator::lane_change::Direction::RIGHT);
    } else if (type == "drive_to") {
      const double yaw = c.contains("yaw") && !c["yaw"].is_null()
                           ? c["yaw"].get<double>()
                           : yawOf(e.getMapPose().orientation);
      json p = {{"x", c.at("x")}, {"y", c.at("y")}, {"z", e.getMapPose().position.z}, {"yaw", yaw}};
      traffic_simulator::RouteOption option;
      if (c.contains("speed") && !c["speed"].is_null()) e.requestSpeedChange(c["speed"].get<double>(), true);
      try {
        e.requestAcquirePosition(toReference(p, cx), option);
      } catch (const std::exception &) {
        // pedestrians may only route to on-lane goals: walk straight there instead
        auto traj = std::make_shared<traffic_simulator_msgs::msg::PolylineTrajectory>();
        traj->initial_distance_offset = 0.0;
        traj->dynamic_constraints_ignorable = true;
        traj->base_time = api_.getCurrentTime();
        traj->closed = false;
        traffic_simulator_msgs::msg::Vertex v0, v;  // SS2 needs >= 2 vertices
        v0.time = v.time = std::numeric_limits<double>::quiet_NaN();
        v0.position = e.getMapPose();
        v.position = toReference(p, cx);
        traj->shape.vertices.push_back(v0);
        traj->shape.vertices.push_back(v);
        e.requestFollowTrajectory(traj);
        on_trajectory_.insert(name);
      }
    } else if (type == "drive_straight") {
      try {
        e.requestWalkStraight();  // pedestrians only
      } catch (const std::exception &) {
        // vehicles: follow a straight 300 m polyline along the current heading
        const auto p0 = e.getMapPose();
        const double yaw = yawOf(p0.orientation);
        auto traj = std::make_shared<traffic_simulator_msgs::msg::PolylineTrajectory>();
        traj->initial_distance_offset = 0.0;
        traj->dynamic_constraints_ignorable = true;
        traj->base_time = api_.getCurrentTime();
        traj->closed = false;
        traffic_simulator_msgs::msg::Vertex v0, v;
        v0.time = v.time = std::numeric_limits<double>::quiet_NaN();
        v0.position = p0;
        v.position = makePose(p0.position.x + 300.0 * std::cos(yaw), p0.position.y + 300.0 * std::sin(yaw),
                              p0.position.z, yaw);
        traj->shape.vertices.push_back(v0);
        traj->shape.vertices.push_back(v);
        e.requestFollowTrajectory(traj);
        on_trajectory_.insert(name);
      }
    } else if (type == "set_pose") {
      json p = {{"x", c.at("x")}, {"y", c.at("y")}, {"z", e.getMapPose().position.z}, {"yaw", c.at("yaw")}};
      // EntityBase::setMapPose() is ego-only; setStatus() teleports any entity
      const auto st = static_cast<traffic_simulator::EntityStatus>(e.getCanonicalizedStatus());
      e.setStatus(toReference(p, cx), st.action_status);
      if (c.contains("speed") && !c["speed"].is_null()) e.setLinearVelocity(c["speed"].get<double>());
    } else if (type == "stop") {
      e.requestSpeedChange(0.0, true);
    } else if (type == "despawn") {
      api_.despawn(name);
      despawned_.insert(name);
    } else if (type == "follow_trajectory") {
      auto traj = std::make_shared<traffic_simulator_msgs::msg::PolylineTrajectory>();
      traj->initial_distance_offset = 0.0;
      traj->dynamic_constraints_ignorable = true;  // SS2 only supports followingMode=position
      traj->base_time = api_.getCurrentTime();
      traj->closed = false;
      if (c.at("points").size() < 2) {  // SS2 needs >= 2 vertices: start from here
        traffic_simulator_msgs::msg::Vertex v0;
        v0.time = std::numeric_limits<double>::quiet_NaN();
        v0.position = e.getMapPose();
        traj->shape.vertices.push_back(v0);
      }
      for (const auto & pt : c.at("points")) {
        traffic_simulator_msgs::msg::Vertex v;
        v.time = std::numeric_limits<double>::quiet_NaN();
        v.position = makePose(pt[0].get<double>(), pt[1].get<double>(), e.getMapPose().position.z, 0.0);
        traj->shape.vertices.push_back(v);
      }
      if (c.contains("speed") && !c["speed"].is_null()) e.requestSpeedChange(c["speed"].get<double>(), true);
      e.requestFollowTrajectory(traj);
      on_trajectory_.insert(name);
    }
  }

  // ------------------------------------------------------------ step
  json onStep(const json & req)
  {
    for (const auto & c : req.value("commands", json::array())) {
      try {
        applyCommand(c);
      } catch (const std::exception & ex) {
        RCLCPP_WARN_STREAM(get_logger(), "command " << c.dump() << " failed: " << ex.what());
      }
    }
    updateFramePaced();
    return stateJson();
  }

  json stateJson()
  {
    json ents = json::object();
    std::vector<std::string> alive;
    for (const auto & name : names_) {
      if (despawned_.count(name) || !api_.isEntityExist(name)) continue;
      alive.push_back(name);
      const auto & e = api_.getEntity(name);
      const auto & pose = e.getMapPose();
      const double yaw = yawOf(pose.orientation);
      const double cx = center_x_.count(name) ? center_x_[name] : 0.0;
      const auto & st = e.getCanonicalizedStatus();
      json j = {
        {"x", pose.position.x + cx * std::cos(yaw)},
        {"y", pose.position.y + cx * std::sin(yaw)},
        {"z", pose.position.z},
        {"yaw", yaw},
        {"speed", e.getCurrentTwist().linear.x},
        {"accel", e.getCurrentAccel().linear.x},
        {"lanelet_id", -1}, {"s", 0.0}, {"offset", 0.0}};
      if (st.isInLanelet()) {
        const auto & lp = st.getLaneletPose();
        j["lanelet_id"] = lp.lanelet_id;
        j["s"] = lp.s;
        j["offset"] = lp.offset;
      }
      ents[name] = j;
    }
    json collisions = json::array();
    if (!ego_name_.empty() && api_.isEntityExist(ego_name_)) {
      for (const auto & n : alive) {
        if (n == ego_name_) continue;
        try {
          if (api_.checkCollision(ego_name_, n)) collisions.push_back({ego_name_, n});
        } catch (...) {
        }
      }
    }
    json ego = json::object();
    if (!ego_name_.empty() && api_.isEntityExist(ego_name_)) {
      auto & eg = api_.getEgoEntity(ego_name_);
      ego["engaged"] = eg.isEngaged();
      try { ego["action"] = eg.getCurrentAction(); } catch (...) { ego["action"] = ""; }
      try { ego["mrm_state"] = eg.getMinimumRiskManeuverStateName(); } catch (...) { ego["mrm_state"] = ""; }
      try { ego["emergency"] = eg.getEmergencyStateName(); } catch (...) { ego["emergency"] = ""; }
      ego["goal_reached"] = eg.getCurrentAction() == "ARRIVED_GOAL" ||
                            eg.getCurrentAction() == "Arrived";
    }
    return {{"ok", true}, {"time", api_.getCurrentTime()},
            {"wall", std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count()},
            {"schedule_resets", schedule_resets_}, {"entities", ents},
            {"collisions", collisions}, {"ego", ego}};
  }

  traffic_simulator::API api_;
  void * ctx_{nullptr};
  void * sock_{nullptr};
  int bridge_port_{7777};
  bool attach_sensors_{true};
  bool attach_tl_detector_{true};
  double real_time_factor_{1.0};
  double step_time_{0.05};
  std::chrono::steady_clock::time_point last_update_;
  std::chrono::steady_clock::time_point schedule_origin_;
  std::int64_t frames_since_origin_{0};
  std::int64_t schedule_resets_{0};
  bool schedule_started_{false};
  rclcpp::TimerBase::SharedPtr timer_;
  rclcpp::GenericPublisher::SharedPtr tl_relay_pub_;
  rclcpp::GenericSubscription::SharedPtr tl_relay_sub_;
  std::string ego_name_;
  std::vector<std::string> names_;
  std::set<std::string> despawned_;
  // entities currently in FollowTrajectoryAction (SS2's waypoint controller throws -- and
  // kills the whole simulation step -- when such an entity is asked to slow to ~0 m/s)
  std::set<std::string> on_trajectory_;
  std::unordered_map<std::string, double> center_x_;
};
}  // namespace adsfuzz

int main(int argc, char * argv[])
{
  rclcpp::init(argc, argv);
  rclcpp::NodeOptions options;
  auto node = std::make_shared<adsfuzz::BridgeNode>(options);
  rclcpp::spin(node);
  rclcpp::shutdown();
  return 0;
}
