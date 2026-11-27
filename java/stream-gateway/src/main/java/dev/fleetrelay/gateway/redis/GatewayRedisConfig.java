package dev.fleetrelay.gateway.redis;

import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

@Configuration
public class GatewayRedisConfig {

    @Bean(destroyMethod = "close")
    GatewayRedis gatewayRedis() {
        return new GatewayRedis();
    }
}
