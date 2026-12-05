-- KEYS[1] = room:{id}:presence
-- ARGV[1] = presence_timeout (segundos)
-- ARGV[2] = channel (room:{id}:events)

local t = redis.call("TIME")
local now = tonumber(t[1]) + (tonumber(t[2]) / 1000000)
local cutoff = now - tonumber(ARGV[1])
local max_score = "(" .. string.format("%.6f", cutoff)

local expired = redis.call("ZRANGEBYSCORE", KEYS[1], "-inf", max_score)
local removed_users = {}

for _, user in ipairs(expired) do
    if redis.call("ZREM", KEYS[1], user) == 1 then
        table.insert(removed_users, user)
        local event_json = cjson.encode({
            type = "presence",
            seq = cjson.null,
            data = {
                user = user,
                status = "offline"
            }
        })
        redis.call("PUBLISH", ARGV[2], event_json)
    end
end

return removed_users